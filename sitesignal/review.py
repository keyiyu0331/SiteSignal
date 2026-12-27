"""Every reviewer action, and the rules about what may be closed in bulk. The app only draws.

A flag is decided when a person sends a query about it, records it as a deviation, or closes it
with a reason. The LLM dismissing a flag, or the critic dropping it, is not a decision.
"""
from __future__ import annotations

import uuid

from sitesignal.data.snapshot import Snapshot
from sitesignal.grouping import make_group
from sitesignal.schemas import DECIDED, Finding, Group
from sitesignal.store import Store

LINES = {"small": "Small visit deviations", "nothing_to_ask": "LLM found nothing to ask"}
_METHOD = {"small": "bulk: small deviations", "nothing_to_ask": "bulk: nothing to ask"}


def flags_by_group(store: Store) -> dict[str, list[Finding]]:
    out: dict[str, list[Finding]] = {}
    for f in store.findings():
        out.setdefault(f.group_id, []).append(f)
    return out


def undecided(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.status not in DECIDED]


def nothing_to_ask(f: Finding) -> bool:
    """The LLM steps ended with no question about this visit: the judge answered "record", or the
    critic dropped the judge's question with a citation that code confirmed."""
    return f.answer == "record" or f.critic_verdict == "drop"


def list_reason(group: Group, f: Finding) -> str:
    """The reason shown next to a visit in the "nothing to ask" list."""
    if f.critic_verdict == "drop":
        return f"Second review: {f.critic_reason} (The first review wanted to ask the site.)"
    return group.explanation


def bulk_line(group: Group, findings: list[Finding]) -> str | None:
    """The bulk line a group belongs to, or None if a person must open it.

    `findings` are all flags of the group, decided ones included. Only visit dates qualify.
    """
    if group.error_type != "R4":
        return None
    if group.kind == "small_deviations":
        return "small"
    if (group.kind == "patient" and group.explained_by == "llm" and not group.manual_review
            and findings and all(nothing_to_ask(f) for f in findings)):
        return "nothing_to_ask"
    return None


def progress(store: Store) -> tuple[int, int]:
    """(flags decided by a person, all flags)"""
    fs = store.findings()
    return len(fs) - len(undecided(fs)), len(fs)


def can_send(group: Group, text: str, ticked: list[str]) -> bool:
    """The draft only fits the flags it was written for; other selections need new text."""
    if not text.strip() or not ticked:
        return False
    return text.strip() != group.draft_query.strip() or set(ticked) == set(group.query_covers)


def _take(store: Store, group_id: str, flag_ids: list[str]) -> tuple[Group, list[Finding]]:
    group = store.group(group_id)
    if group is None or not flag_ids or not set(flag_ids) <= set(group.flag_ids):
        raise ValueError("Select flags of this group. The list may have changed; reload the page.")
    findings = [store.finding(i) for i in dict.fromkeys(flag_ids)]
    if len(undecided(findings)) != len(findings):
        raise ValueError("A selected flag is already decided. Reload the page.")
    return group, findings


def send_query(store: Store, group_id: str, flag_ids: list[str], text: str, reviewer: str) -> str:
    """Queue one query for these flags. Returns the query ID."""
    group, findings = _take(store, group_id, flag_ids)
    if group.kind == "small_deviations":
        raise ValueError("One query cannot cover several patients. Use Review separately first.")
    if not can_send(group, text, flag_ids):
        raise ValueError("The query text does not match the selected flags. Edit or redraft it.")
    query_id = "Q-" + uuid.uuid4().hex[:8]
    for f in findings:
        store.decide(f.candidate.id, "accepted", reviewer, query_text=text.strip(), query_id=query_id)
    return query_id


def record(store: Store, group_id: str, flag_ids: list[str], reviewer: str, method: str = "individual") -> None:
    """Write the flags to the deviation log, without a query."""
    _, findings = _take(store, group_id, flag_ids)
    if any(f.candidate.error_type != "R4" for f in findings):
        raise ValueError("Only visit-date flags can be recorded as a deviation.")
    for f in findings:
        store.decide(f.candidate.id, "recorded", reviewer, method=method)


def close(store: Store, group_id: str, flag_ids: list[str], reason: str, reviewer: str) -> None:
    _, findings = _take(store, group_id, flag_ids)
    if not reason.strip():
        raise ValueError("Closing a flag needs a reason.")
    for f in findings:
        store.decide(f.candidate.id, "rejected", reviewer, reason=reason.strip())


def line_members(store: Store, line: str) -> list[tuple[Group, list[Finding]]]:
    """Groups of a bulk line with their undecided flags, as they are now."""
    by_group = flags_by_group(store)
    out = [(g, undecided(by_group.get(g.id, []))) for g in store.groups()
           if bulk_line(g, by_group.get(g.id, [])) == line]
    return [(g, fs) for g, fs in out if fs]


def record_line(store: Store, line: str, reviewer: str) -> int:
    """Record every undecided flag of a bulk line. Returns how many."""
    n = 0
    for g, fs in line_members(store, line):
        record(store, g.id, [f.candidate.id for f in fs], reviewer, method=_METHOD[line])
        n += len(fs)
    return n


def separate(store: Store, flag_ids: list[str], reviewer: str) -> list[Group]:
    """Move flags out of their group into one group per patient. Remembered on later runs."""
    findings = [store.finding(i) for i in dict.fromkeys(flag_ids)]
    if not findings or None in findings or len(undecided(findings)) != len(findings):
        raise ValueError("Select undecided flags. The list may have changed; reload the page.")
    store.separate([f.candidate.id for f in findings], reviewer)

    new = []
    for unit in dict.fromkeys((f.candidate.usubjid, f.candidate.error_type) for f in findings):
        moving = [f for f in findings if (f.candidate.usubjid, f.candidate.error_type) == unit]
        sources = [store.group(i) for i in dict.fromkeys(f.group_id for f in moving)]
        existing = [g for g in store.groups() if g.kind == "separated" and (g.usubjid, g.error_type) == unit]
        for g in existing:     # one separated group per patient and check type
            moving += [f for f in undecided([store.finding(i) for i in g.flag_ids]) if f not in moving]
        sources += [g for g in existing if g not in sources]
        group = make_group("separated", [f.candidate for f in moving])
        texts = list(dict.fromkeys(g.explanation for g in sources if g and g.explained_by == "llm"))
        if texts and all(f.explained_by == "llm" for f in moving):
            group = group.model_copy(update={
                "explanation": "\n".join(texts), "explained_by": "llm",
                "citations": [c for g in sources if g for c in g.citations]})
        moved = {f.candidate.id for f in moving}
        for g in sources:
            if g is None:
                continue
            left = [i for i in g.flag_ids if i not in moved]
            store.delete_group(g.id)
            if left:
                store.save_group(g.model_copy(update={
                    "flag_ids": left, "query_covers": [i for i in g.query_covers if i in left]}))
        store.save_group(group)
        for f in moving:
            store.save_finding(f.model_copy(update={"group_id": group.id}))
        new.append(group)
    return new


def reopen(store: Store, flag_id: str, reviewer: str) -> None:
    """Undo a decision. If the flag's group is gone (it was decided in an earlier run), make one."""
    f = store.finding(flag_id)
    if f is None or f.status not in DECIDED:
        raise ValueError("Only a decided flag can be reopened.")
    store.decide(flag_id, "reopened", reviewer)
    if store.group(f.group_id) is None:
        group = make_group("site" if f.candidate.level == "site" else "patient", [f.candidate])
        store.save_group(group)
        store.save_finding(store.finding(flag_id).model_copy(update={"group_id": group.id}))


# ------------------------------------------------------------------------------ exports
def _made_here(store: Store, decision: str) -> list[tuple[dict, Finding]]:
    """Decisions made in this run database. Carried ones were exported with their own run."""
    rows = [d for d in store.latest_decisions().values() if d["decision"] == decision and not d["carried"]]
    return [(d, f) for d in rows if (f := store.finding(d["finding_id"]))]


def query_rows(store: Store) -> list[dict]:
    """One row per query, listing every record it is about."""
    out: dict[str, dict] = {}
    records: dict[str, list[str]] = {}
    for d, f in _made_here(store, "accepted"):
        c = f.candidate
        out.setdefault(d["query_id"], {
            "query_id": d["query_id"], "site": c.siteid, "subject": c.usubjid or "", "check_type": c.error_type,
            "records": "", "query_text": d["query_text"], "approved_by": d["reviewer"],
            "approved_at": d["decided_at"]})
        records.setdefault(d["query_id"], []).extend(c.recids)
    for qid, row in out.items():
        row["records"] = "; ".join(dict.fromkeys(records[qid]))
    return list(out.values())


def deviation_rows(store: Store, snap: Snapshot) -> list[dict]:
    """One row per visit recorded as a deviation."""
    out = []
    for d, f in _made_here(store, "recorded"):
        c, rec = f.candidate, snap.record(f.candidate.recids[0]) or {}
        out.append({"flag_id": c.id, "site": c.siteid, "subject": c.usubjid, "visit": rec.get("VISIT", ""),
                    "actual_date": rec.get("SVSTDTC", ""), **{k: c.facts.get(k) for k in (
                        "planned_date", "days_from_planned", "window_days")},
                    "method": d["method"], "approved_by": d["reviewer"], "approved_at": d["decided_at"]})
    return out


def suggestion(group: Group, findings: list[Finding]) -> str:
    """What the queue proposes for the group's undecided flags."""
    if group.manual_review:
        return "Manual review"
    if group.explained_by == "rule":
        return "Not reviewed by the LLM" if group.not_reviewed else "Rule-written"
    todo = [f for f in undecided(findings) if f.status == "open"]
    if any(f.answer == "ask" for f in todo):
        return "Note to the monitoring lead" if group.kind == "site" else "Ask the site: 1 query"
    return "Nothing to ask" if any(f.answer == "record" for f in todo) else "LLM suggests dismissing"
