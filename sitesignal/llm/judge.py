"""Step 3: judge one candidate, explain it, and draft the query."""
from __future__ import annotations

import json

from sitesignal.data.snapshot import Snapshot
from sitesignal.llm.client import LLM
from sitesignal.schemas import ERROR_TYPES, Candidate, Check, Judgment

PROMPT = "judge_v1"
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
