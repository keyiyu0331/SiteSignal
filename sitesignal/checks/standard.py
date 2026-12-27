"""Standard checks: rules that hold for any study. Code only, no LLM.

Each detector takes the snapshot and its Check and returns candidates. Checks
marked "needs judgment" raise candidates that the LLM step must confirm.
"""
from __future__ import annotations

import difflib
from itertools import permutations

import pandas as pd

from sitesignal.data.snapshot import Snapshot
from sitesignal.schemas import Candidate, Check, candidate_id
from sitesignal.util import is_malformed_date, iso, to_date, to_date_floor, to_dates, to_num

CLINIC_VISITS = ["1", "2", "3", "4", "5", "7", "8", "9", "10", "11", "12", "13"]
DATE_COLUMNS = {
    "DM": ["DMDTC", "RFSTDTC"], "AE": ["AEDTC", "AESTDTC", "AEENDTC"],
    "CM": ["CMDTC", "CMSTDTC", "CMENDTC"], "EX": ["EXSTDTC", "EXENDTC"], "LB": ["LBDTC"],
    "VS": ["VSDTC"], "SV": ["SVSTDTC", "SVENDTC"], "DS": ["DSSTDTC"], "MH": ["MHDTC", "MHSTDTC"],
}
ORGAN_LABS = {"ALT": "liver", "AST": "liver", "BILI": "liver", "CREAT": "kidney"}


def _cand(check: Check, row, recids, summary, *, context=(), facts=None, priority=1.0) -> Candidate:
    return Candidate(
        id=candidate_id(check.error_type, list(recids)), check_id=check.id,
        error_type=check.error_type, level="record", usubjid=row["USUBJID"],
        siteid=row["SITEID"], recids=list(recids), context_recids=list(context),
        summary=summary, facts=facts or {}, priority=priority)


def date_logic(snap: Snapshot, check: Check) -> list[Candidate]:
    """R1: an end date before its start date."""
    out = []
    for dom in ("AE", "CM"):
        df, st, en = snap[dom], dom + "STDTC", dom + "ENDTC"
        s, e = to_dates(df[st]), to_dates(df[en])
        for _, r in df[e < s].iterrows():
            days = (to_date(r[st]) - to_date(r[en])).days
            what = r["AETERM"] if dom == "AE" else r["CMTRT"]
            out.append(_cand(check, r, [r["RECID"]],
                             f"{en} {r[en]} is {days} day(s) before {st} {r[st]} for '{what}'.",
                             facts={"days_end_before_start": days}, priority=2.0))
    return out


def dosing_after_discontinuation(snap: Snapshot, check: Check) -> list[Candidate]:
    """R2: study drug exposure that ends after the subject's disposition date."""
    ds = snap["DS"].drop_duplicates("USUBJID").set_index("USUBJID")
    out = []
    for _, r in snap["EX"].iterrows():
        if r["USUBJID"] not in ds.index:
            continue
        d = ds.loc[r["USUBJID"]]
        days = (to_date(r["EXENDTC"]) - to_date(d["DSSTDTC"])).days
        if pd.notna(days) and days > 0:
            out.append(_cand(
                check, r, [r["RECID"], d["RECID"]],
                f"Exposure end date {r['EXENDTC']} is {days} day(s) after the disposition "
                f"date {d['DSSTDTC']} ({d['DSDECOD']}).",
                facts={"days_after_disposition": int(days)}, priority=3.0))
    return out


def discontinuation_without_event(snap: Snapshot, check: Check) -> list[Candidate]:
    """R3: discontinued due to an adverse event, but no event is active near that date."""
    window = int(check.logic.get("window_days", 30))
    ae = snap["AE"]
    out = []
    for _, r in snap["DS"][snap["DS"]["DSDECOD"] == "ADVERSE EVENT"].iterrows():
        dsdt = to_date(r["DSSTDTC"])
        if pd.isna(dsdt):
            continue
        rows = ae[ae["USUBJID"] == r["USUBJID"]]
        start = rows["AESTDTC"].map(to_date_floor)
        end = to_dates(rows["AEENDTC"])
        active = (start.isna() | (start <= dsdt)) & (end.isna() | (end >= dsdt - pd.Timedelta(days=window)))
        if not active.any():
            out.append(_cand(
                check, r, [r["RECID"]],
                f"Disposition is ADVERSE EVENT on {r['DSSTDTC']}, but no adverse event is "
                f"recorded as active in the {window} days before that date.",
                context=list(rows["RECID"]),
                facts={"window_days": window, "adverse_events_on_file": len(rows)}, priority=3.0))
    return out


def unit_mixup(snap: Snapshot, check: Check) -> list[Candidate]:
    """R9: a value that fits the other unit system better than the unit recorded."""
    vs = snap["VS"]
    v = to_num(vs["VSORRES"])
    out = []

    temp = vs[(vs["VSTESTCD"] == "TEMP")]
    for i, r in temp.iterrows():
        if r["VSORRESU"] == "F" and 30 <= v[i] <= 45:
            as_f = v[i] * 1.8 + 32
            out.append(_cand(check, r, [r["RECID"]],
                             f"Temperature {r['VSORRES']} is recorded in F at {r['VISIT']}. "
                             f"Read as Celsius it is {as_f:.1f} F.",
                             facts={"value_if_celsius_in_F": round(as_f, 1)}, priority=2.0))
        elif r["VSORRESU"] == "C" and v[i] >= 80:
            out.append(_cand(check, r, [r["RECID"]],
                             f"Temperature {r['VSORRES']} is recorded in C at {r['VISIT']}.",
                             priority=2.0))

    wt = vs[(vs["VSTESTCD"] == "WEIGHT") & v.notna()]
    for usubjid, g in wt.groupby("USUBJID"):
        if len(g) < 3 or g["VSORRESU"].nunique() != 1:
            continue
        vals = v[g.index]
        for i, r in g.iterrows():
            others = vals.drop(i)
            ratio = vals[i] / others.median()
            unit = r["VSORRESU"]
            if (unit == "LB" and 0.40 <= ratio <= 0.50) or (unit == "kg" and 2.0 <= ratio <= 2.4):
                out.append(_cand(
                    check, r, [r["RECID"]],
                    f"Weight {r['VSORRES']} {unit} at {r['VISIT']} is {ratio:.2f} times the "
                    f"subject's median of {others.median():.1f} {unit} at other visits; the "
                    f"ratio between kilograms and pounds is 0.45.",
                    context=list(g["RECID"].drop(i))[:8],
                    facts={"ratio_to_subject_median": round(float(ratio), 2),
                           "subject_median_other_visits": round(float(others.median()), 1)},
                    priority=2.0))
    return out


def malformed_date(snap: Snapshot, check: Check) -> list[Candidate]:
    """R10: a date that is not a real date, or a form date that disagrees with its visit."""
    out = []
    for dom, cols in DATE_COLUMNS.items():
        df = snap[dom]
        for col in cols:
            for _, r in df[df[col].map(is_malformed_date)].iterrows():
                y, a, b = (r[col][:10].split("-") + ["", ""])[:3]
                swapped = f"{y}-{b}-{a}"
                fixable = pd.notna(to_date(swapped))
                out.append(_cand(
                    check, r, [r["RECID"]],
                    f"{col} '{r[col]}' is not a valid date."
                    + (f" With day and month exchanged it reads {swapped}." if fixable else ""),
                    facts={"valid_if_day_month_swapped": swapped if fixable else None},
                    priority=2.0))

    sv = snap["SV"].set_index(["USUBJID", "VISITNUM"])
    sv = sv[~sv.index.duplicated()]
    vs = snap["VS"]
    for (usubjid, vn), g in vs.groupby(["USUBJID", "VISITNUM"], sort=False):
        if (usubjid, vn) not in sv.index:
            continue
        visit = sv.loc[(usubjid, vn)]
        dates = set(g["VSDTC"].str[:10])
        dates.discard(visit["SVSTDTC"])
        dates = {d for d in dates if d and not is_malformed_date(d)}
        if not dates:
            continue
        d = sorted(dates)[0]
        swapped = f"{d[:4]}-{d[8:10]}-{d[5:7]}"
        match = swapped == visit["SVSTDTC"]
        r = g.iloc[0]
        out.append(_cand(
            check, r, [visit["RECID"]] + list(g["RECID"]),
            f"Vital signs for {r['VISIT']} are dated {d}, but the visit is dated "
            f"{visit['SVSTDTC']}."
            + (" The two dates match when day and month are exchanged." if match else ""),
            facts={"vital_sign_date": d, "visit_date": visit["SVSTDTC"],
                   "match_if_day_month_swapped": match}, priority=2.0))
    return out


def missing_visit_page(snap: Snapshot, check: Check) -> list[Candidate]:
    """R12: a clinic visit took place but has no vital-sign records."""
    visits = check.logic.get("visits", CLINIC_VISITS)
    vs = snap["VS"]
    have = set(zip(vs["USUBJID"], vs["VISITNUM"]))
    out = []
    for _, r in snap["SV"][snap["SV"]["VISITNUM"].isin(visits)].iterrows():
        if (r["USUBJID"], r["VISITNUM"]) not in have:
            out.append(_cand(check, r, [r["RECID"]],
                             f"Visit {r['VISIT']} is recorded on {r['SVSTDTC']}, but no vital "
                             f"signs are entered for it.", priority=1.5))
    return out


def lab_without_event(snap: Snapshot, check: Check) -> list[Candidate]:
    """R7 (needs judgment): liver or kidney value above N times the upper limit.

    The rule finds the value. Whether a recorded adverse event already accounts
    for it is a reading task, left to the LLM step.
    """
    mult = float(check.logic.get("times_upper_limit", 3))
    lb, ae, mh = snap["LB"], snap["AE"], snap["MH"]
    val, hi = to_num(lb["LBORRES"]), to_num(lb["LBORNRHI"])
    out = []
    for i, r in lb[lb["LBTESTCD"].isin(ORGAN_LABS) & (val > mult * hi)].iterrows():
        ratio = val[i] / hi[i]
        events = ae[ae["USUBJID"] == r["USUBJID"]]["RECID"]
        history = mh[mh["USUBJID"] == r["USUBJID"]]["RECID"]
        out.append(_cand(
            check, r, [r["RECID"]],
            f"{r['LBTEST']} is {r['LBORRES']} {r['LBORRESU']} at {r['VISIT']} "
            f"({r['LBDTC'][:10]}), {ratio:.1f} times the upper limit of {r['LBORNRHI']}.",
            context=list(events) + list(history)[:15],
            facts={"times_upper_limit": round(float(ratio), 1), "organ": ORGAN_LABS[r["LBTESTCD"]],
                   "adverse_events_on_file": len(events)},
            priority=3.0 + min(float(ratio), 10) / 10))
    return out


def duplicate_event(snap: Snapshot, check: Check) -> list[Candidate]:
    """R8 (needs judgment): two adverse events that may be one event entered twice.

    Raised when two events of one subject start within `max_days_apart` and either
    share a coded term, or one is not coded yet and the reported terms are similar.
    Two events with different coded terms are different events and are not raised.
    """
    max_days = int(check.logic.get("max_days_apart", 1))
    min_sim = float(check.logic.get("min_term_similarity", 0.6))
    ae = snap["AE"]
    out = []
    for usubjid, g in ae.groupby("USUBJID", sort=False):
        rows = g.assign(_s=to_dates(g["AESTDTC"])).dropna(subset=["_s"]).to_dict("records")
        for a in range(len(rows)):
            for b in range(a + 1, len(rows)):
                x, y = rows[a], rows[b]
                if abs((x["_s"] - y["_s"]).days) > max_days:
                    continue
                sim = difflib.SequenceMatcher(None, x["AETERM"], y["AETERM"]).ratio()
                same_code = x["AEDECOD"] and x["AEDECOD"] == y["AEDECOD"]
                one_uncoded = not x["AEDECOD"] or not y["AEDECOD"]
                if same_code or (one_uncoded and sim >= min_sim):
                    out.append(_cand(
                        check, x, [x["RECID"], y["RECID"]],
                        f"Two adverse events start within {max_days} day(s): '{x['AETERM']}' "
                        f"({x['AESTDTC']}) and '{y['AETERM']}' ({y['AESTDTC']}).",
                        facts={"term_similarity": round(sim, 2), "same_coded_term": bool(same_code)},
                        priority=1.5))
    return out


def _transpositions(s: str) -> set[str]:
    return {"".join(p) for p in permutations(s)} - {s}


def transposed_digits(snap: Snapshot, check: Check) -> list[Candidate]:
    """R11 (needs judgment): a vital sign far from the subject's other values that
    falls back inside the subject's usual range when its digits are reordered."""
    min_rel = float(check.logic.get("min_relative_deviation", 0.20))
    vs = snap["VS"]
    vs = vs[vs["VSTESTCD"].isin(["SYSBP", "DIABP", "PULSE"]) & vs["VSORRES"].str.fullmatch(r"\d{2,3}")]
    v = to_num(vs["VSORRES"])
    out = []
    for (usubjid, test), g in vs.groupby(["USUBJID", "VSTESTCD"], sort=False):
        if len(g) < 6:
            continue
        vals = v[g.index]
        med = vals.median()
        mad = (vals - med).abs().median()
        far = (vals - med).abs() > max(min_rel * med, 3 * 1.4826 * mad)
        for i in vals.index[far]:
            others = vals.drop(i)
            lo, hi = others.quantile(0.05), others.quantile(0.95)
            fits = sorted(int(s) for s in _transpositions(g.at[i, "VSORRES"])
                          if not s.startswith("0") and lo <= int(s) <= hi)
            if not fits:
                continue
            r = g.loc[i]
            near = g.drop(i).assign(_d=(to_num(g["VISITNUM"]) - float(r["VISITNUM"])).abs())
            out.append(_cand(
                check, r, [r["RECID"]],
                f"{r['VSTEST']} {r['VSORRES']} at {r['VISIT']} is far from this subject's "
                f"other values (median {med:.0f}, usual range {lo:.0f}-{hi:.0f}). With its "
                f"digits reordered it reads {fits[0]}, which is inside that range.",
                context=list(near.sort_values("_d")["RECID"])[:10],
                facts={"subject_median": float(med), "usual_low": float(lo), "usual_high": float(hi),
                       "value_if_digits_reordered": fits[0]},
                priority=1.5))
    return out


DETECTORS = {
    "R1": date_logic, "R2": dosing_after_discontinuation, "R3": discontinuation_without_event,
    "R7": lab_without_event, "R8": duplicate_event, "R9": unit_mixup, "R10": malformed_date,
    "R11": transposed_digits, "R12": missing_visit_page,
}
