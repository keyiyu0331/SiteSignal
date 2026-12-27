"""Sort flags into groups that are reviewed and decided together. Code only.

Rules, in order:
1. A site-level flag is its own group.
2. A flag the reviewer pulled out goes to a "separated" group per patient and check type.
3. Visit-date flags of a patient whose flags are ALL small go to one study-wide group.
4. A visit-date flag far from the patient's other flags stands alone.
5. Everything else: one group per patient and check type.

Rules 3 and 4 look at all of a patient's flags, decided ones included, so a small deviation
left over from a patient with larger ones cannot slip into the study-wide group later.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from statistics import median

from sitesignal.schemas import Candidate, Group

SMALL_DAYS = 2       # days outside the allowed window
ODD_DAYS = 10        # days from the median of the patient's other flags
ODD_MIN_FLAGS = 3


def rule_query(kind: str, candidates: list[Candidate]) -> str:
    if kind == "small_deviations" or not candidates:
        return ""
    c = candidates[0]
    who = f"site {c.siteid}" if kind == "site" else f"subject {c.usubjid}"
    return (f"For {who}: {' '.join(x.summary for x in candidates)} "
            "Please review the attached records and confirm or correct the data.")


def make_group(kind: str, candidates: list[Candidate]) -> Group:
    """A group with rule-written text."""
    cands = sorted(candidates, key=lambda c: (-c.priority, c.id))
    ids = [c.id for c in cands]
    study_wide = kind == "small_deviations"
    key = kind + "|" + "|".join(sorted(ids))
    return Group(
        id="G-" + hashlib.sha1(key.encode()).hexdigest()[:10], kind=kind, error_type=cands[0].error_type,
        usubjid=None if study_wide else cands[0].usubjid, siteid="" if study_wide else cands[0].siteid,
        flag_ids=ids, priority=cands[0].priority, explanation="\n".join(c.summary for c in cands),
        draft_query=rule_query(kind, cands), query_covers=ids)


def _is_odd(c: Candidate, patient_flags: list[Candidate]) -> bool:
    if len(patient_flags) < ODD_MIN_FLAGS:
        return False
    others = [x.facts["days_from_planned"] for x in patient_flags if x.id != c.id]
    return abs(c.facts["days_from_planned"] - median(others)) > ODD_DAYS


def build_groups(candidates: list[Candidate], decided: set[str], separated: set[str]) -> list[Group]:
    """Group every undecided flag. `candidates` holds all flags, decided ones included."""
    visits = defaultdict(list)
    for c in candidates:
        if c.error_type == "R4":
            visits[c.usubjid].append(c)
    all_small = {u for u, fs in visits.items() if all(f.facts["days_outside_window"] <= SMALL_DAYS for f in fs)}

    buckets: dict[tuple, list[Candidate]] = defaultdict(list)
    for c in candidates:
        if c.id in decided:
            continue
        if c.level == "site":
            key = ("site", c.id)
        elif c.id in separated:
            key = ("separated", c.usubjid, c.error_type)
        elif c.error_type == "R4" and c.usubjid in all_small:
            key = ("small_deviations",)
        elif c.error_type == "R4" and _is_odd(c, visits[c.usubjid]):
            key = ("odd_one_out", c.id)
        else:
            key = ("patient", c.usubjid, c.error_type)
        buckets[key].append(c)
    return sorted((make_group(k[0], cs) for k, cs in buckets.items()), key=lambda g: (-g.priority, g.id))
