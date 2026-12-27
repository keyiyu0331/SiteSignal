"""Simulated operational layer: entry log, query log and audit trail.

No public dataset carries these records, so they are drawn from the fixed
distributions in BASE. They are NOT calibrated to real studies. Results on this
layer show that the detection mechanism works on data of this shape, nothing more.

Tables written to the snapshot:
    ENTRY  one row per entered form (central-lab results arrive by transfer and
           have no entry row)
    QUERY  queries raised on entered forms
    AUDIT  changes made after first entry
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from sitesignal.data.snapshot import Snapshot
from sitesignal.util import iso, to_dates

BASE = {
    "delay_median_days_range": (2.0, 5.0),  # each site draws its own normal median
    "delay_sigma": 0.8,                     # lognormal shape of entry delay
    "query_rate": 0.03,                     # queries per entered form
    "query_open_after_days": (1, 20),
    "response_median_days": 5.0,
    "response_sigma": 0.7,
    "data_changed_share": 0.40,             # share of closed queries that change data
    "self_correction_rate": 0.01,           # forms corrected by the site within a week
    "late_edit_days": (31, 120),
}

# Collection date per form type. Vital signs are one form per visit.
FORM_DATE = {"DM": "DMDTC", "MH": "MHDTC", "AE": "AEDTC", "CM": "CMDTC", "EX": "EXSTDTC",
             "DS": "DSSTDTC", "SV": "SVSTDTC"}


def _forms(snap: Snapshot) -> pd.DataFrame:
    parts = []
    for dom, col in FORM_DATE.items():
        df = snap[dom]
        parts.append(pd.DataFrame({"SITEID": df["SITEID"], "FORM": dom, "REF": df["RECID"],
                                   "COLLECTED": to_dates(df[col])}))
    vs = snap["VS"].drop_duplicates(["USUBJID", "VISITNUM"])
    sv = snap["SV"]
    sv_date = dict(zip(zip(sv["USUBJID"], sv["VISITNUM"]), sv["SVSTDTC"]))
    keys = list(zip(vs["USUBJID"], vs["VISITNUM"]))
    parts.append(pd.DataFrame({
        "SITEID": vs["SITEID"].values, "FORM": "VS",
        "REF": ["VSFORM:%s:%s" % k for k in keys],
        "COLLECTED": to_dates(pd.Series([sv_date.get(k, "") for k in keys])).values,
    }))
    forms = pd.concat(parts, ignore_index=True)
    return forms[forms["COLLECTED"].notna()].reset_index(drop=True)


def generate(snap: Snapshot, seed: int, overrides: dict[str, dict] | None = None) -> None:
    """Add ENTRY, QUERY and AUDIT tables to `snap` in place.

    `overrides` maps a site to changed parameters (injected signals S3-S5):
    delay_median_days, query_rate_multiplier, response_median_days, late_edit_share.
    """
    rng = np.random.default_rng(seed)
    overrides = overrides or {}
    cut = snap.cut_date
    forms = _forms(snap)

    entry_parts, queries, audits = [], [], []
    for site in sorted(forms["SITEID"].unique()):
        o = overrides.get(site, {})
        f = forms[forms["SITEID"] == site].copy()
        normal_median = rng.uniform(*BASE["delay_median_days_range"])
        median = o.get("delay_median_days", normal_median)
        delay = np.round(rng.lognormal(np.log(median), BASE["delay_sigma"], len(f)))
        f["ENTERED"] = np.minimum(f["COLLECTED"] + pd.to_timedelta(delay, unit="D"), cut)
        entry_parts.append(f)

        rate = BASE["query_rate"] * o.get("query_rate_multiplier", 1.0)
        resp_median = o.get("response_median_days", BASE["response_median_days"])
        for i in rng.choice(len(f), size=min(rng.poisson(rate * len(f)), len(f)), replace=False):
            row = f.iloc[i]
            opened = row["ENTERED"] + pd.Timedelta(days=int(rng.integers(
                BASE["query_open_after_days"][0], BASE["query_open_after_days"][1] + 1)))
            if opened > cut:
                continue
            resp = int(np.ceil(rng.lognormal(np.log(resp_median), BASE["response_sigma"])))
            closed = opened + pd.Timedelta(days=resp)
            is_closed = closed <= cut
            changed = is_closed and rng.random() < BASE["data_changed_share"]
            queries.append({
                "SITEID": site, "REF": row["REF"], "FORM": row["FORM"], "OPENED": iso(opened),
                "CLOSED": iso(closed) if is_closed else "",
                "STATUS": "CLOSED" if is_closed else "OPEN",
                "OUTCOME": ("DATA CHANGED" if changed else "CONFIRMED") if is_closed else "",
                "RESPONSE_DAYS": str(resp) if is_closed else "",
            })
            if changed:
                audits.append((site, row, closed, "Query response"))

        for i in np.flatnonzero(rng.random(len(f)) < BASE["self_correction_rate"]):
            row = f.iloc[i]
            when = row["ENTERED"] + pd.Timedelta(days=int(rng.integers(0, 8)))
            if when <= cut:
                audits.append((site, row, when, "Entry error"))

        share = o.get("late_edit_share", 0.0)
        if share:
            target = f[f["FORM"].isin(["DM", "MH", "VS"])]
            for i in np.flatnonzero(rng.random(len(target)) < share):
                row = target.iloc[i]
                when = row["ENTERED"] + pd.Timedelta(days=int(rng.integers(
                    BASE["late_edit_days"][0], BASE["late_edit_days"][1] + 1)))
                if when <= cut:
                    audits.append((site, row, when, "Site correction"))

    entry = pd.concat(entry_parts, ignore_index=True)
    entry["DELAY_DAYS"] = (entry["ENTERED"] - entry["COLLECTED"]).dt.days.astype(str)
    entry["COLLECTED"] = entry["COLLECTED"].map(iso)
    entry["ENTERED"] = entry["ENTERED"].map(iso)
    entry.insert(0, "RECID", "ENTRY:" + entry["REF"])

    query = pd.DataFrame(queries, columns=["SITEID", "REF", "FORM", "OPENED", "CLOSED", "STATUS",
                                           "OUTCOME", "RESPONSE_DAYS"])
    query.insert(0, "RECID", [f"QUERY:{i + 1:05d}" for i in range(len(query))])

    audit = pd.DataFrame([{
        "SITEID": site, "REF": row["REF"], "FORM": row["FORM"], "ENTERED": iso(row["ENTERED"]),
        "CHANGED": iso(when), "DAYS_AFTER_ENTRY": str((when - row["ENTERED"]).days),
        "REASON": reason,
    } for site, row, when, reason in audits],
        columns=["SITEID", "REF", "FORM", "ENTERED", "CHANGED", "DAYS_AFTER_ENTRY", "REASON"])
    audit.insert(0, "RECID", [f"AUDIT:{i + 1:05d}" for i in range(len(audit))])

    snap.tables.update({"ENTRY": entry, "QUERY": query, "AUDIT": audit})
    snap.meta["operational_layer"] = "simulated"
    snap.invalidate()
