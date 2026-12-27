"""Step 4: a second pass that tries to refute a finding. Runs once per finding."""
from __future__ import annotations

import json

from sitesignal.data.snapshot import Snapshot
from sitesignal.llm.client import LLM
from sitesignal.llm.judge import _records, flag_payload, group_records, header
from sitesignal.schemas import ERROR_TYPES, Candidate, CriticVerdict, Finding, Group, GroupCritique

PROMPT = "critic_v1"
GROUP_PROMPT = "critic_v2"
SUBJECT_TABLES = ["DM", "DS", "EX", "AE", "CM", "MH"]
MAX_PER_TABLE = 60


def wider_records(snap: Snapshot, finding: Finding) -> list[dict]:
    """The subject's other records (or every site's statistics) for the critic to search."""
    c = finding.candidate
    seen = set(c.recids)
    recids: list[str] = list(c.context_recids)
    if c.level == "site":
        recids += list(snap["SITESTAT"]["RECID"])
    else:
        for t in SUBJECT_TABLES:
            df = snap[t]
            recids += list(df[df["USUBJID"] == c.usubjid]["RECID"])[:MAX_PER_TABLE]
    unique = [r for r in dict.fromkeys(recids) if r not in seen]
    return _records(snap, unique)


def build_input(snap: Snapshot, finding: Finding) -> str:
    c = finding.candidate
    return json.dumps({
        "finding": {
            "type": ERROR_TYPES.get(c.error_type, c.error_type), "level": c.level,
            "subject": c.usubjid, "site": c.siteid,
            "snapshot_date": snap.cut_date.strftime("%Y-%m-%d"),
            "rule_summary": c.summary, "facts": c.facts,
            "first_reviewer_classification": finding.classification,
            "first_reviewer_explanation": finding.explanation,
            "draft_query": finding.draft_query,
        },
        "finding_records": _records(snap, c.recids),
        "other_records": wider_records(snap, finding),
    }, indent=1)


def critique(llm: LLM, snap: Snapshot, finding: Finding) -> CriticVerdict:
    return llm.call("critic", PROMPT, build_input(snap, finding), CriticVerdict, ref=finding.candidate.id)


# ------------------------------------------------------------------------------ groups
def group_wider_records(snap: Snapshot, group: Group, cands: dict[str, Candidate], exclude: set[str]) -> list[dict]:
    """The subject's other records (or every site's statistics) for the critic to search."""
    recids = [r for f in group.flag_ids for r in cands[f].recids + cands[f].context_recids]
    if cands[group.flag_ids[0]].level == "site":
        recids += list(snap["SITESTAT"]["RECID"])
    else:
        for t in SUBJECT_TABLES:
            df = snap[t]
            recids += list(df[df["USUBJID"] == group.usubjid]["RECID"])[:MAX_PER_TABLE]
    return _records(snap, [r for r in dict.fromkeys(recids) if r not in exclude])


def build_group_input(snap: Snapshot, group: Group, cands: dict[str, Candidate], ask_ids: list[str]) -> str:
    main = group_records(snap, cands, ask_ids)["records"]
    return json.dumps({
        **header(snap, group, cands),
        "flags": [{k: v for k, v in f.items() if k not in ("rule", "protocol_quote")}
                  for f in flag_payload(group, cands, {}, ask_ids)],
        "first_reviewer_explanation": group.explanation, "draft_query": group.draft_query,
        "flag_records": main,
        "other_records": group_wider_records(snap, group, cands, {r["RECID"] for r in main}),
    }, indent=1)


def critique_group(llm: LLM, snap: Snapshot, group: Group, cands: dict[str, Candidate],
                   ask_ids: list[str]) -> GroupCritique:
    return llm.call("critic", GROUP_PROMPT, build_group_input(snap, group, cands, ask_ids), GroupCritique,
                    ref=group.id)
