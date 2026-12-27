"""Site-level statistics and signals. Code only.

`site_statistics` writes one row per site into the snapshot as table SITESTAT
(record ID `SITE:<id>`), so that a finding can cite a statistic and the citation
check can confirm it, exactly as for clinical records.

Thresholds are fixed here and were set on the untouched pilot data, before any
injected case was run.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import stats

from sitesignal.data.snapshot import Snapshot
from sitesignal.schemas import Candidate, Check, candidate_id
from sitesignal.util import to_date, to_dates, to_num

THRESHOLDS = {
    "min_subjects": 5,              # smaller sites are reported but never flagged
    "S1_max_rate_ratio": 0.6,       # site AE rate / rate at all other sites
    "S1_max_p": 0.001,
    "S2_min_digit_preference": 0.75,  # share of BP values ending in 0 or 5
    "S2_max_sd_ratio": 0.5,           # within-subject BP spread / other sites
    "S3_min_delay_ratio": 3.0,
    "S3_min_delay_days": 10,
    "S4_min_rate_ratio": 2.0,
    "S4_max_p": 0.001,
    "S5_min_late_edits_per_100": 5.0,
    "S5_min_ratio": 3.0,
    "S6_min_patients": 5,             # patients at the site with a visit outside its window
    "S6_min_ratio": 1.5,              # share of visits outside the window / other sites
    "S6_max_p": 0.001,
}
SIMULATED = {"S3", "S4", "S5"}


def _fmt(x, nd=2) -> str:
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return ""
    return f"{x:.{nd}f}" if isinstance(x, (float, np.floating)) else str(x)


def site_statistics(snap: Snapshot) -> pd.DataFrame:
    dm, ae, vs, ds = snap["DM"], snap["AE"], snap["VS"], snap["DS"]
    cut = snap.cut_date

    start = to_dates(dm["RFSTDTC"])
    stop = dm["USUBJID"].map(ds.drop_duplicates("USUBJID").set_index("USUBJID")["DSSTDTC"].map(to_date))
    months = ((stop.fillna(cut) - start).dt.days.clip(lower=1) / 30.44)
    expo = months.groupby(dm["SITEID"]).sum()
    n_subj = dm.groupby("SITEID").size()
    n_ae = ae.groupby("SITEID").size().reindex(n_subj.index, fill_value=0)

    bp = vs[vs["VSTESTCD"].isin(["SYSBP", "DIABP"])].assign(v=lambda d: to_num(d["VSORRES"])).dropna(subset=["v"])
    bp_pref = (bp["v"] % 5 == 0).groupby(bp["SITEID"]).mean()
    sys_sd = (vs[vs["VSTESTCD"] == "SYSBP"].assign(v=lambda d: to_num(d["VSORRES"]))
              .groupby(["SITEID", "USUBJID"])["v"].std().groupby("SITEID").median())

    has_op = "ENTRY" in snap.tables
    if has_op:
        entry, query, audit = snap["ENTRY"], snap["QUERY"], snap["AUDIT"]
        delay = to_num(entry["DELAY_DAYS"])
        forms = entry.groupby("SITEID").size()
        n_query = query.groupby("SITEID").size().reindex(n_subj.index, fill_value=0)
        resp = to_num(query["RESPONSE_DAYS"]).groupby(query["SITEID"]).median()
        late = audit[to_num(audit["DAYS_AFTER_ENTRY"]) > 30].groupby("SITEID").size().reindex(
            n_subj.index, fill_value=0)

    rows = []
    for site in n_subj.index:
        other = n_subj.index != site
        rate = n_ae[site] / expo[site]
        rate_o = n_ae[other].sum() / expo[other].sum() or float("nan")
        row = {
            "RECID": f"SITE:{site}", "SITEID": site, "N_SUBJECTS": int(n_subj[site]),
            "SUBJECT_MONTHS": _fmt(float(expo[site]), 1), "AE_COUNT": int(n_ae[site]),
            "AE_PER_SUBJECT_MONTH": _fmt(float(rate)),
            "AE_PER_SUBJECT_MONTH_OTHER_SITES": _fmt(float(rate_o)),
            "AE_RATE_RATIO": _fmt(float(rate / rate_o)),
            "AE_LOW_P": f"{stats.poisson.cdf(n_ae[site], rate_o * expo[site]):.2g}",
            "BP_SHARE_ENDING_0_OR_5": _fmt(float(bp_pref.get(site, np.nan))),
            "BP_SHARE_ENDING_0_OR_5_OTHER_SITES": _fmt(float((bp[bp["SITEID"] != site]["v"] % 5 == 0).mean())),
            "SYSBP_WITHIN_SUBJECT_SD": _fmt(float(sys_sd.get(site, np.nan)), 1),
            "SYSBP_WITHIN_SUBJECT_SD_OTHER_SITES": _fmt(float(sys_sd[sys_sd.index != site].median()), 1),
        }
        if has_op:
            mine = entry["SITEID"] == site
            q_rate = 100 * n_query[site] / forms[site]
            q_rate_o = 100 * n_query[other].sum() / forms[other].sum()
            late_o = 100 * late[other].sum() / forms[other].sum()
            row.update({
                "FORMS_ENTERED": int(forms[site]),
                "ENTRY_DELAY_MEDIAN_DAYS": _fmt(float(delay[mine].median()), 1),
                "ENTRY_DELAY_MEDIAN_DAYS_OTHER_SITES": _fmt(float(delay[~mine].median()), 1),
                "QUERY_COUNT": int(n_query[site]),
                "QUERIES_PER_100_FORMS": _fmt(float(q_rate)),
                "QUERIES_PER_100_FORMS_OTHER_SITES": _fmt(float(q_rate_o)),
                "QUERY_HIGH_P": f"{stats.poisson.sf(n_query[site] - 1, q_rate_o / 100 * forms[site]):.2g}",
                "QUERY_RESPONSE_MEDIAN_DAYS": _fmt(float(resp.get(site, np.nan)), 1),
                "LATE_EDIT_COUNT": int(late[site]),
                "LATE_EDITS_PER_100_FORMS": _fmt(float(100 * late[site] / forms[site])),
                "LATE_EDITS_PER_100_FORMS_OTHER_SITES": _fmt(float(late_o)),
            })
        rows.append({k: str(v) for k, v in row.items()})
    table = pd.DataFrame(rows)
    snap.tables["SITESTAT"] = table
    snap.invalidate()
    return table


def _num(row, key) -> float:
    try:
        return float(row.get(key, ""))
    except ValueError:
        return float("nan")


def _signal(row, etype: str):
    """Return (summary, facts, strength) if the site crosses the threshold for `etype`."""
    T, site = THRESHOLDS, row["SITEID"]
    if etype == "S1":
        ratio, p = _num(row, "AE_RATE_RATIO"), _num(row, "AE_LOW_P")
        if ratio <= T["S1_max_rate_ratio"] and p < T["S1_max_p"]:
            return (f"Site {site} reports {row['AE_PER_SUBJECT_MONTH']} adverse events per "
                    f"subject-month against {row['AE_PER_SUBJECT_MONTH_OTHER_SITES']} at all "
                    f"other sites (ratio {row['AE_RATE_RATIO']}; {row['AE_COUNT']} events, "
                    f"{row['N_SUBJECTS']} subjects).", {"rate_ratio": ratio}, 1 - ratio)
    elif etype == "S2":
        pref, sd, sd_o = (_num(row, "BP_SHARE_ENDING_0_OR_5"), _num(row, "SYSBP_WITHIN_SUBJECT_SD"),
                          _num(row, "SYSBP_WITHIN_SUBJECT_SD_OTHER_SITES"))
        low_sd = sd / sd_o <= T["S2_max_sd_ratio"]
        if pref >= T["S2_min_digit_preference"] or low_sd:
            return (f"At site {site}, {pref:.0%} of blood-pressure values end in 0 or 5 "
                    f"({_num(row, 'BP_SHARE_ENDING_0_OR_5_OTHER_SITES'):.0%} at other sites), and "
                    f"the typical within-subject spread of systolic pressure is {sd:.1f} mmHg "
                    f"({sd_o:.1f} at other sites).",
                    {"digit_preference": pref, "sd_ratio": round(sd / sd_o, 2)}, pref)
    elif etype == "S3":
        d, d_o = _num(row, "ENTRY_DELAY_MEDIAN_DAYS"), _num(row, "ENTRY_DELAY_MEDIAN_DAYS_OTHER_SITES")
        if d >= T["S3_min_delay_days"] and d >= T["S3_min_delay_ratio"] * d_o:
            return (f"Site {site} enters data a median of {d:.0f} days after collection, "
                    f"against {d_o:.0f} days at other sites.", {"delay_ratio": round(d / d_o, 1)},
                    min(d / 30, 1))
    elif etype == "S4":
        q, q_o, p = (_num(row, "QUERIES_PER_100_FORMS"), _num(row, "QUERIES_PER_100_FORMS_OTHER_SITES"),
                     _num(row, "QUERY_HIGH_P"))
        if q >= T["S4_min_rate_ratio"] * q_o and p < T["S4_max_p"]:
            return (f"Site {site} has {q:.1f} queries per 100 forms against {q_o:.1f} at other "
                    f"sites, with a median response time of "
                    f"{row['QUERY_RESPONSE_MEDIAN_DAYS']} days.", {"rate_ratio": round(q / q_o, 1)},
                    min(q / q_o / 5, 1))
    elif etype == "S5":
        e, e_o = _num(row, "LATE_EDITS_PER_100_FORMS"), _num(row, "LATE_EDITS_PER_100_FORMS_OTHER_SITES")
        if e >= T["S5_min_late_edits_per_100"] and e >= T["S5_min_ratio"] * max(e_o, 0.1):
            return (f"Site {site} changed {row['LATE_EDIT_COUNT']} forms more than 30 days after "
                    f"entry ({e:.1f} per 100 forms, against {e_o:.1f} at other sites).",
                    {"late_edits_per_100_forms": e}, min(e / 20, 1))
    return None


def run(snap: Snapshot, check: Check) -> list[Candidate]:
    table = snap.tables.get("SITESTAT")
    if table is None:
        table = site_statistics(snap)
    etype = check.error_type
    if etype in SIMULATED and "FORMS_ENTERED" not in table.columns:
        return []
    out = []
    for row in table.to_dict("records"):
        if int(row["N_SUBJECTS"]) < THRESHOLDS["min_subjects"]:
            continue
        hit = _signal(row, etype)
        if hit:
            summary, facts, strength = hit
            if etype in SIMULATED:
                facts["simulated_operational_data"] = True
            out.append(Candidate(
                id=candidate_id(etype, [row["RECID"]]), check_id=check.id, error_type=etype,
                level="site", siteid=row["SITEID"], recids=[row["RECID"]], summary=summary,
                facts=facts, priority=4.0 + float(strength)))
    return out


def visit_pattern(snap: Snapshot, checks: list[Check], r4: list[Candidate], check: Check) -> list[Candidate]:
    """S6: sites where visits outside the protocol window cluster.

    Needs the visit-date flags the approved R4 checks raised. Writes the counts into SITESTAT
    so that a finding can cite them.
    """
    sv = snap["SV"]
    checked = pd.Series(False, index=sv.index)
    for c in checks:
        if c.error_type == "R4":
            visits = {str(v) for w in c.logic["windows"] for v in w["visits"]}
            anchored = set(sv.loc[sv["VISITNUM"] == str(c.logic.get("anchor_visit", 3)), "USUBJID"])
            checked |= sv["VISITNUM"].isin(visits) & sv["USUBJID"].isin(anchored)
    # A stored flag may come from a check that was edited since: count only visits checked now.
    visits_checked = set(sv.loc[checked, "RECID"])
    r4 = [c for c in r4 if c.recids[0] in visits_checked]
    if not r4 or not checked.any():
        return []
    n = sv[checked].groupby("SITEID").size()
    late, patients = pd.Series([c.siteid for c in r4]).value_counts(), {}
    for c in r4:
        patients.setdefault(c.siteid, set()).add(c.usubjid)

    T, total, total_late, out, stat = THRESHOLDS, int(n.sum()), len(r4), [], {}
    for site_id in n.index:
        b, a = int(n[site_id]), int(late.get(site_id, 0))
        other_b, other_a = total - b, total_late - a
        share, other = a / b, other_a / other_b if other_b else float("nan")
        p = float(stats.fisher_exact([[a, b - a], [other_a, other_b - other_a]], "greater")[1])
        n_pat = len(patients.get(site_id, ()))
        stat[site_id] = {"VISITS_CHECKED": str(b), "VISITS_OUT_OF_WINDOW": str(a),
                         "VISITS_OUT_OF_WINDOW_SHARE": _fmt(share),
                         "VISITS_OUT_OF_WINDOW_SHARE_OTHER_SITES": _fmt(other),
                         "SUBJECTS_OUT_OF_WINDOW": str(n_pat), "VISITS_OUT_OF_WINDOW_P": f"{p:.2g}"}
        if n_pat >= T["S6_min_patients"] and share >= T["S6_min_ratio"] * other and p < T["S6_max_p"]:
            recid = f"SITE:{site_id}"
            out.append(Candidate(
                id=candidate_id("S6", [recid]), check_id=check.id, error_type="S6", level="site", siteid=site_id,
                recids=[recid], priority=4.0 + min(share, 1.0),
                summary=f"At site {site_id}, {a} of {b} visits ({share:.0%}) took place outside the protocol "
                        f"window, against {other:.0%} at all other sites. {n_pat} subjects are affected.",
                facts={"share_ratio": round(share / other, 2) if other else None}))
    table = snap.tables["SITESTAT"]
    for col in next(iter(stat.values())):
        table[col] = table["SITEID"].map(lambda s: stat.get(s, {}).get(col, ""))
    snap.invalidate()
    return out


def rebuild_statistics(snap: Snapshot, checks: list[Check], r4: list[Candidate]) -> None:
    """Fill SITESTAT for a stored run, without detecting again. `r4` are its visit-date flags."""
    site_statistics(snap)
    approved = [c for c in checks if c.status == "approved"]
    for c in approved:
        if c.error_type == "S6":
            visit_pattern(snap, approved, r4, c)
