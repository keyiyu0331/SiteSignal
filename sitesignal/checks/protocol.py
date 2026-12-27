"""Protocol checks: rules that come from this study's protocol.

The LLM proposes them (step 1) as structured logic from a small fixed vocabulary;
a person approves them; this module executes them. The LLM never writes code.

Logic vocabulary:
    value_range            {"table", "field", "min", "max"}
    visit_window           {"anchor_visit", "windows": [{"visits": [...], "days": n}]}
    prohibited_medication  {"terms": [...], "lookback_days": n, "min_name_similarity": x}
"""
from __future__ import annotations

import difflib
import re

import pandas as pd

from sitesignal.data.snapshot import Snapshot
from sitesignal.schemas import Candidate, Check, candidate_id
from sitesignal.util import iso, to_date, to_date_floor, to_num

MIN_NAME_SIMILARITY = 0.85   # "DONEPIZIL" matches donepezil (0.89); "VITAMIN" does not match Ritalin (0.71)
SKIPPED_ROUTES = {"TOPICAL"}

LOGIC_TYPES = ["value_range", "visit_window", "prohibited_medication"]


def _cand(check, row, recids, summary, **kw) -> Candidate:
    return Candidate(id=candidate_id(check.error_type, list(recids)), check_id=check.id,
                     error_type=check.error_type, level="record", usubjid=row["USUBJID"],
                     siteid=row["SITEID"], recids=list(recids), summary=summary, **kw)


def value_range(snap: Snapshot, check: Check) -> list[Candidate]:
    lg = check.logic
    df = snap[lg["table"]]
    v = to_num(df[lg["field"]])
    lo, hi = lg.get("min"), lg.get("max")
    bad = pd.Series(False, index=df.index)
    if lo is not None:
        bad |= v < lo
    if hi is not None:
        bad |= v > hi
    limit = " to ".join(str(x) for x in (lo, hi) if x is not None)
    return [_cand(check, r, [r["RECID"]],
                  f"{lg['field']} is {r[lg['field']]}; the protocol requires "
                  f"{'at least ' + str(lo) if hi is None else 'at most ' + str(hi) if lo is None else limit}.",
                  facts={"min": lo, "max": hi}, priority=3.0)
            for _, r in df[bad].iterrows()]


def visit_window(snap: Snapshot, check: Check) -> list[Candidate]:
    lg = check.logic
    window = {str(v): int(w["days"]) for w in lg["windows"] for v in w["visits"]}
    sv = snap["SV"]
    anchor = sv[sv["VISITNUM"] == str(lg.get("anchor_visit", 3))].drop_duplicates("USUBJID")
    anchor = anchor.set_index("USUBJID")
    out = []
    for _, r in sv[sv["VISITNUM"].isin(window)].iterrows():
        if r["USUBJID"] not in anchor.index:
            continue
        a = anchor.loc[r["USUBJID"]]
        actual, base = to_date(r["SVSTDTC"]), to_date(a["SVSTDTC"])
        day = to_num(pd.Series([r["VISITDY"]]))[0]
        if pd.isna(actual) or pd.isna(base) or pd.isna(day):
            continue
        planned = base + pd.Timedelta(days=int(day) - 1)
        dev, win = (actual - planned).days, window[r["VISITNUM"]]
        if abs(dev) > win:
            out.append(_cand(
                check, r, [r["RECID"], a["RECID"]],
                f"{r['VISIT']} took place on {r['SVSTDTC']}, {abs(dev)} day(s) "
                f"{'after' if dev > 0 else 'before'} its planned date {iso(planned)} "
                f"(counted from {a['VISIT']} on {a['SVSTDTC']}). The allowed window is "
                f"+/-{win} days.",
                facts={"planned_date": iso(planned), "days_from_planned": int(dev),
                       "window_days": win, "days_outside_window": abs(dev) - win},
                priority=1.0 + min(abs(dev) - win, 20) / 20))
    return out


def _name_similarity(text: str, terms: list[str]) -> tuple[float, str]:
    best, best_term = 0.0, ""
    tokens = [t for t in re.split(r"[^A-Z0-9]+", text.upper()) if len(t) >= 4]
    for term in terms:
        term = term.upper()
        for tok in tokens + [text.upper()]:
            s = 1.0 if term in tok else difflib.SequenceMatcher(None, tok, term).ratio()
            if s > best:
                best, best_term = s, term
    return best, best_term


def prohibited_medication(snap: Snapshot, check: Check) -> list[Candidate]:
    """Medication whose name resembles a prohibited term and whose use reaches into
    the look-back window before enrollment (or continues after it).

    The name match allows for a misspelling, not for a different name: whether the
    medication really is a prohibited one is a reading task, left to the LLM step.
    Medication applied to the skin (route TOPICAL) is skipped: the rules are about
    drugs that act on the whole body.
    """
    lg = check.logic
    terms = lg["terms"]
    lookback = int(lg.get("lookback_days", 30))
    min_sim = float(lg.get("min_name_similarity", MIN_NAME_SIMILARITY))
    dm = snap["DM"].set_index("USUBJID")
    out = []
    for _, r in snap["CM"].iterrows():
        sim, term = max(_name_similarity(r["CMTRT"], terms), _name_similarity(r["CMDECOD"], terms))
        if sim < min_sim or r["USUBJID"] not in dm.index or str(r.get("CMROUTE", "")).strip().upper() in SKIPPED_ROUTES:
            continue
        d = dm.loc[r["USUBJID"]]
        enrolled, end = to_date(d["RFSTDTC"]), to_date_floor(r["CMENDTC"])
        if pd.isna(enrolled) or (pd.notna(end) and end < enrolled - pd.Timedelta(days=lookback)):
            continue
        start = to_date_floor(r["CMSTDTC"])
        out.append(_cand(
            check, r, [r["RECID"], d["RECID"]],
            f"'{r['CMTRT']}' (start {r['CMSTDTC'] or 'unknown'}, end "
            f"{r['CMENDTC'] or 'none recorded'}) resembles the prohibited term '{term}'. "
            f"The subject enrolled on {d['RFSTDTC']}; the protocol excludes use within "
            f"{lookback} days before enrollment and during the study.",
            facts={"closest_prohibited_term": term, "name_similarity": round(sim, 2),
                   "lookback_days": lookback,
                   "started_on_or_after_enrollment": bool(pd.notna(start) and start >= enrolled),
                   "lookback_start": iso(enrolled - pd.Timedelta(days=lookback))},
            priority=2.0 + sim))
    return out


EXECUTORS = {"value_range": value_range, "visit_window": visit_window,
             "prohibited_medication": prohibited_medication}


def validate_logic(logic: dict, tables: dict | None = None) -> list[str]:
    """Return problems that would stop a proposed check from running.

    With `tables` (the snapshot's tables), a value_range check must also name a table
    and a column that exist. A result stored as test code plus value (LB, VS) is not
    a column of its own, so "VS.PULSE" is refused here instead of failing at run time.
    """
    kind = logic.get("type")
    if kind not in EXECUTORS:
        return [f"unknown logic type {kind!r}"]
    need = {"value_range": ["table", "field"], "visit_window": ["windows"],
            "prohibited_medication": ["terms"]}[kind]
    problems = [f"missing '{k}'" for k in need if not logic.get(k)]
    if kind == "value_range" and logic.get("min") is None and logic.get("max") is None:
        problems.append("needs 'min' or 'max'")
    if kind == "value_range" and tables is not None and not problems:
        table, field = logic["table"], logic["field"]
        if table not in tables:
            problems.append(f"table {table!r} is not in the data")
        elif field not in tables[table].columns:
            problems.append(f"{table} has no column {field!r}")
    return problems


def run(snap: Snapshot, check: Check) -> list[Candidate]:
    if validate_logic(check.logic, snap.tables):
        return []
    return EXECUTORS[check.logic["type"]](snap, check)
