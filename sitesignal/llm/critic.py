"""Step 4: a second pass that tries to refute a finding. Runs once per finding."""
from __future__ import annotations

import json

from sitesignal.data.snapshot import Snapshot
from sitesignal.llm.client import LLM
from sitesignal.llm.judge import _records
from sitesignal.schemas import ERROR_TYPES, CriticVerdict, Finding

PROMPT = "critic_v1"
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
