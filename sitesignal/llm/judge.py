"""Step 3: judge one candidate, explain it, and draft the query."""
from __future__ import annotations

import json

from sitesignal.data.snapshot import Snapshot
from sitesignal.llm.client import LLM
from sitesignal.schemas import ERROR_TYPES, Candidate, Check, Group, GroupJudgment, Judgment, QueryDraft

PROMPT = "judge_v1"
GROUP_PROMPT = "judge_v2"
REDRAFT_PROMPT = "redraft_v1"
_HIDE = {"TABLE"}


def _records(snap: Snapshot, recids: list[str]) -> list[dict]:
    out = []
    for r in recids:
        rec = snap.record(r)
        if rec:
            out.append({k: v for k, v in rec.items() if k not in _HIDE and v != ""})
    return out


def build_input(snap: Snapshot, cand: Candidate, check: Check | None, previous_errors: list[str] | None = None) -> str:
    payload = {
        "check": {"type": ERROR_TYPES.get(cand.error_type, cand.error_type),
                  "rule": check.rule if check else "",
                  "protocol_quote": check.protocol_quote if check else ""},
        "level": cand.level,
        "subject": cand.usubjid, "site": cand.siteid,
        "snapshot_date": snap.cut_date.strftime("%Y-%m-%d"),
        "rule_summary": cand.summary,
        "facts": cand.facts,
        "records": _records(snap, cand.recids),
        "context_records": _records(snap, cand.context_recids),
    }
    if previous_errors:
        payload["previous_attempt_rejected"] = {
            "reason": "The citation check could not confirm these citations. Cite only the "
                      "records above, with values copied exactly.",
            "problems": previous_errors,
        }
    return json.dumps(payload, indent=1)


def judge(llm: LLM, snap: Snapshot, cand: Candidate, check: Check | None,
          previous_errors: list[str] | None = None) -> Judgment:
    return llm.call("judge", PROMPT, build_input(snap, cand, check, previous_errors), Judgment, ref=cand.id)


# ------------------------------------------------------------------------------ groups
def labels(group: Group) -> dict[str, str]:
    """Flag ID -> the short label the LLM sees (F1, F2, ...). Same in every step."""
    return {fid: f"F{i}" for i, fid in enumerate(group.flag_ids, 1)}


def flag_payload(group: Group, cands: dict[str, Candidate], checks: dict[str, Check], flag_ids: list[str]) -> list[dict]:
    out, lab = [], labels(group)
    for fid in flag_ids:
        c = cands[fid]
        check = checks.get(c.check_id)
        out.append({"flag": lab[fid], "rule": check.rule if check else "",
                    "protocol_quote": check.protocol_quote if check else "",
                    "rule_summary": c.summary, "facts": c.facts, "record_ids": c.recids})
    return out


def header(snap: Snapshot, group: Group, cands: dict[str, Candidate]) -> dict:
    return {"check_type": ERROR_TYPES.get(group.error_type, group.error_type),
            "level": cands[group.flag_ids[0]].level, "subject": group.usubjid, "site": group.siteid,
            "snapshot_date": snap.cut_date.strftime("%Y-%m-%d")}


def group_records(snap: Snapshot, cands: dict[str, Candidate], flag_ids: list[str]) -> dict:
    main = list(dict.fromkeys(r for f in flag_ids for r in cands[f].recids))
    context = [r for r in dict.fromkeys(r for f in flag_ids for r in cands[f].context_recids) if r not in set(main)]
    return {"records": _records(snap, main), "context_records": _records(snap, context)}


def _rejected(errors: list[str]) -> dict:
    return {"previous_attempt_rejected": {
        "reason": "Code could not accept the previous answer. Cite only the records above, with values "
                  "copied exactly, and answer every flag once.",
        "problems": errors}}


def build_group_input(snap: Snapshot, group: Group, cands: dict[str, Candidate], checks: dict[str, Check],
                      decided: list[dict], previous_errors: list[str] | None = None) -> str:
    payload = {**header(snap, group, cands), "flags": flag_payload(group, cands, checks, group.flag_ids),
               **group_records(snap, cands, group.flag_ids), "earlier_decisions": decided}
    if previous_errors:
        payload |= _rejected(previous_errors)
    return json.dumps(payload, indent=1)


def judge_group(llm: LLM, snap: Snapshot, group: Group, cands: dict[str, Candidate], checks: dict[str, Check],
                decided: list[dict], previous_errors: list[str] | None = None) -> GroupJudgment:
    return llm.call("judge", GROUP_PROMPT, build_group_input(snap, group, cands, checks, decided, previous_errors),
                    GroupJudgment, ref=group.id)


def answer_problems(group: Group, j: GroupJudgment) -> list[str]:
    """Every flag needs exactly one allowed answer, and an "ask" needs a query."""
    known, given = list(labels(group).values()), [a.flag for a in j.answers]
    out = [f"Flag {x} got {given.count(x)} answers; give exactly one." for x in known if given.count(x) != 1]
    out += [f"There is no flag {x}." for x in dict.fromkeys(given) if x not in known]
    if group.error_type != "R4":
        out += [f'"record" is not allowed for flag {a.flag}; it is only for visit dates.'
                for a in j.answers if a.answer == "record"]
    if any(a.answer == "ask" for a in j.answers) and not j.draft_query.strip():
        out.append('A flag is "ask" but the query is empty.')
    return out


def redraft(llm: LLM, snap: Snapshot, group: Group, cands: dict[str, Candidate], checks: dict[str, Check],
            flag_ids: list[str], previous_errors: list[str] | None = None) -> QueryDraft:
    payload = {**header(snap, group, cands), "flags": flag_payload(group, cands, checks, flag_ids),
               **group_records(snap, cands, flag_ids)}
    if previous_errors:
        payload |= _rejected(previous_errors)
    return llm.call("redraft", REDRAFT_PROMPT, json.dumps(payload, indent=1), QueryDraft, ref=group.id)
