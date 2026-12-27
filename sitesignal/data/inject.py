"""Seeded error injection. The log it returns is the ground truth for evaluation.

This file and its parameters are committed before the detectors for R9-R12 and
S3-S5 are written, so that those detectors are not tuned to the generator.

Every injected item is one log entry:
    {id, type, level, usubjid, siteid, recids, detail, difficulty, negative}
`recids` are the records a correct finding should point at. Hard negatives
(type HN*) look like errors but are not; flagging one is a false alarm.
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from sitesignal.data.snapshot import Snapshot
from sitesignal.util import iso, to_date, to_dates, to_num

RECORD_TYPES = [f"R{i}" for i in range(1, 13)]
SITE_TYPES = ["S1", "S2", "S3", "S4", "S5"]

PARAMS = {
    "record_errors_per_case": (12, 16),
    "site_signals_per_case": (0, 3),
    "min_subjects_for_site_signal": 9,
    "R1_days_before_start": (1, 10),
    "R2_days_after_disposition": (5, 20),
    "R3_window_days": 30,
    "R4_shift_days": (5, 20),
    "R5_age": (40, 49),
    "R6_lookback_days": 30,
    "R7_times_upper_limit": (3.2, 6.0),
    "R11_min_relative_change": 0.25,
    "S1_share_deleted": (0.5, 0.75),
    "S3_entry_delay_median_days": (15, 30),
    "S4_query_rate_multiplier": 3.0,
    "S4_response_median_days": 15,
    "S5_late_edit_share": (0.15, 0.30),
    "hard_negatives_per_case": {"HN1": 1, "HN2": 2},
}

# Visits with a protocol window (section 3.1): +/-3 days for visits 4, 5, 7, 8, 13
# and +/-4 days for visits 9-12, all counted from visit 3.
VISIT_WINDOW = {"4": 3, "5": 3, "7": 3, "8": 3, "13": 3, "9": 4, "10": 4, "11": 4, "12": 4}
CLINIC_VISITS = ["4", "5", "7", "8", "9", "10", "11", "12", "13"]

AD_MEDS = {
    "generic": ["DONEPEZIL", "RIVASTIGMINE", "GALANTAMINE", "TACRINE", "MEMANTINE"],
    "brand": ["ARICEPT", "EXELON", "RAZADYNE", "COGNEX", "NAMENDA"],
    "misspelled": ["DONEPIZIL", "ARRICEPT", "RIVASTIGMIN", "GALANTAMIN", "MEMANTIN HCL"],
}
# Names that resemble an Alzheimer's drug but are not one.
LOOKALIKE_MEDS = ["ARISTOCORT", "EXELDERM CREAM", "COGENTIN", "GALZIN"]

LAB_EVENT_TERMS = {
    "ALT": "ALT INCREASED", "AST": "AST INCREASED",
    "BILI": "BILIRUBIN ELEVATED", "CREAT": "CREATININE INCREASED",
}
ORGAN_TERMS = re.compile(
    r"HEPAT|LIVER|TRANSAMIN|ALT|AST|BILIRUB|JAUNDICE|RENAL|KIDNEY|CREATININE|NEPHR", re.I)

TERM_VARIANTS = [
    ("DIARRHOEA", "DIARRHEA"), ("ERYTHEMA", "REDNESS"), ("PRURITUS", "ITCHING"),
    ("APPLICATION SITE", "PATCH SITE"), ("DIZZINESS", "DIZZY"), ("NAUSEA", "NAUSEATED"),
    ("VOMITING", "EMESIS"), ("HEADACHE", "HEAD ACHE"), ("FATIGUE", "TIREDNESS"),
    ("RASH", "SKIN RASH"), ("COUGH", "COUGHING"), ("IRRITATION", "IRRITATED"),
    ("HYPERHIDROSIS", "EXCESSIVE SWEATING"), ("SYNCOPE", "FAINTING"),
]


def vary_term(term: str, severity: str) -> str:
    """Reword an adverse-event term the way a second entry of the same event might."""
    for a, b in TERM_VARIANTS:
        if a in term:
            return term.replace(a, b)
    return f"{severity or 'MILD'} {term}".strip()


class Injector:
    def __init__(self, snap: Snapshot, seed: int):
        self.snap = snap
        self.t = snap.tables
        self.cut = snap.cut_date
        self.rng = np.random.default_rng(seed)
        self.log: list[dict] = []
        self.used: set[str] = set()          # subjects that already carry an injection
        self.blocked_sites: set[str] = set()  # sites with a clinical site-level signal
        self.op_overrides: dict[str, dict] = {}
        dm = self.t["DM"]
        self.site_of = dm.set_index("USUBJID")["SITEID"].to_dict()
        self.enrolled = dm.set_index("USUBJID")["RFSTDTC"].map(to_date).to_dict()

    # -- helpers ---------------------------------------------------------------
    def _free(self, df: pd.DataFrame) -> pd.Series:
        return ~df["USUBJID"].isin(self.used) & ~df["SITEID"].isin(self.blocked_sites)

    def _pick(self, df: pd.DataFrame):
        """Pick one row label at random; None if nothing qualifies."""
        if len(df) == 0:
            return None
        return df.index[int(self.rng.integers(len(df)))]

    def _randint(self, lo_hi) -> int:
        return int(self.rng.integers(lo_hi[0], lo_hi[1] + 1))

    def _add(self, type_: str, usubjid: str | None, siteid: str, recids: list[str], detail: str,
             level: str = "record", **extra) -> None:
        if usubjid:
            self.used.add(usubjid)
        self.log.append({
            "id": f"INJ-{len(self.log) + 1:03d}", "type": type_, "level": level,
            "usubjid": usubjid, "siteid": siteid, "recids": recids, "detail": detail,
            "negative": type_.startswith("HN"), **extra,
        })

    def _new_row(self, dom: str, usubjid: str, values: dict) -> str:
        df = self.t[dom]
        seq = to_num(df[dom + "SEQ"]).max()
        seq = str(int(seq) + 1 if pd.notna(seq) else 1)
        row = {c: "" for c in df.columns}
        row.update(values)
        row.update({"USUBJID": usubjid, "SITEID": self.site_of[usubjid], dom + "SEQ": seq,
                    "RECID": f"{dom}:{usubjid}:{seq}"})
        self.t[dom] = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
        return row["RECID"]

    # -- record-level errors ---------------------------------------------------
    def r1(self) -> bool:
        """Date logic: end date moved before start date."""
        dom = str(self.rng.choice(["AE", "CM"]))
        df, st, en = self.t[dom], dom + "STDTC", dom + "ENDTC"
        s, e = to_dates(df[st]), to_dates(df[en])
        i = self._pick(df[self._free(df) & s.notna() & e.notna() & (e >= s)])
        if i is None:
            return False
        new_end = iso(s[i] - pd.Timedelta(days=self._randint(PARAMS["R1_days_before_start"])))
        old = df.at[i, en]
        df.at[i, en] = new_end
        self._add("R1", df.at[i, "USUBJID"], df.at[i, "SITEID"], [df.at[i, "RECID"]],
                  f"{en} changed from {old} to {new_end}, before {st} {df.at[i, st]}")
        return True

    def r2(self) -> bool:
        """Dosing after discontinuation: last exposure end date moved past the disposition date."""
        ds, ex = self.t["DS"], self.t["EX"]
        cand = ds[self._free(ds) & ds["USUBJID"].isin(ex["USUBJID"])]
        for i in self.rng.permutation(cand.index):
            dsdt = to_date(ds.at[i, "DSSTDTC"])
            room = (self.cut - dsdt).days
            if pd.isna(dsdt) or room < PARAMS["R2_days_after_disposition"][0]:
                continue
            k = min(self._randint(PARAMS["R2_days_after_disposition"]), room)
            rows = ex[ex["USUBJID"] == ds.at[i, "USUBJID"]]
            j = to_dates(rows["EXSTDTC"]).idxmax()
            old, new = ex.at[j, "EXENDTC"], iso(dsdt + pd.Timedelta(days=k))
            ex.at[j, "EXENDTC"] = new
            self._add("R2", ds.at[i, "USUBJID"], ds.at[i, "SITEID"],
                      [ex.at[j, "RECID"], ds.at[i, "RECID"]],
                      f"EXENDTC changed from {old or 'blank'} to {new}, "
                      f"{k} days after disposition on {iso(dsdt)}")
            return True
        return False

    def r3(self) -> bool:
        """Discontinued due to an adverse event, but the events near that date are deleted."""
        ds, ae = self.t["DS"], self.t["AE"]
        cand = ds[self._free(ds) & (ds["DSDECOD"] == "ADVERSE EVENT")]
        for i in self.rng.permutation(cand.index):
            usubjid, dsdt = ds.at[i, "USUBJID"], to_date(ds.at[i, "DSSTDTC"])
            rows = ae[ae["USUBJID"] == usubjid]
            start = to_dates(rows["AESTDTC"])
            end = to_dates(rows["AEENDTC"])
            lo = dsdt - pd.Timedelta(days=PARAMS["R3_window_days"])
            near = rows[(start.isna() | (start <= dsdt)) & (end.isna() | (end >= lo))]
            if len(near) == 0:
                continue
            self.t["AE"] = ae.drop(index=near.index).reset_index(drop=True)
            self._add("R3", usubjid, ds.at[i, "SITEID"], [ds.at[i, "RECID"]],
                      f"deleted {len(near)} adverse events active within "
                      f"{PARAMS['R3_window_days']} days before disposition on {iso(dsdt)}",
                      deleted_recids=list(near["RECID"]))
            return True
        return False

    def r4(self) -> bool:
        """Visit out of window: one in-window visit shifted by 5-20 days."""
        sv = self.t["SV"]
        base = sv[sv["VISITNUM"] == "3"].set_index("USUBJID")["SVSTDTC"].map(to_date)
        cand = sv[self._free(sv) & sv["VISITNUM"].isin(VISIT_WINDOW) & sv["USUBJID"].isin(base.index)]
        for i in self.rng.permutation(cand.index):
            usubjid, vn = sv.at[i, "USUBJID"], sv.at[i, "VISITNUM"]
            actual = to_date(sv.at[i, "SVSTDTC"])
            planned = base[usubjid] + pd.Timedelta(days=int(float(sv.at[i, "VISITDY"])) - 1)
            win = VISIT_WINDOW[vn]
            if pd.isna(actual) or abs((actual - planned).days) > win:
                continue  # already out of window in the source data
            shift = self._randint(PARAMS["R4_shift_days"]) + win
            for sign in self.rng.permutation([1, -1]):
                new = planned + pd.Timedelta(days=int(sign) * shift)
                if base[usubjid] < new <= self.cut:
                    break
            else:
                continue
            old, new_s = sv.at[i, "SVSTDTC"], iso(new)
            sv.at[i, "SVSTDTC"] = sv.at[i, "SVENDTC"] = new_s
            for dom, col in (("VS", "VSDTC"), ("LB", "LBDTC")):
                df = self.t[dom]
                m = (df["USUBJID"] == usubjid) & (df["VISITNUM"] == vn)
                df.loc[m, col] = new_s + df.loc[m, col].str[10:]
            self._add("R4", usubjid, sv.at[i, "SITEID"], [sv.at[i, "RECID"]],
                      f"visit {vn} moved from {old} to {new_s}; planned {iso(planned)}, "
                      f"window +/-{win} days", visitnum=vn)
            return True
        return False

    def r5(self) -> bool:
        """Eligibility: age set below the protocol minimum of 50."""
        dm = self.t["DM"]
        i = self._pick(dm[self._free(dm)])
        if i is None:
            return False
        old, new = dm.at[i, "AGE"], str(self._randint(PARAMS["R5_age"]))
        dm.at[i, "AGE"] = new
        self._add("R5", dm.at[i, "USUBJID"], dm.at[i, "SITEID"], [dm.at[i, "RECID"]],
                  f"AGE changed from {old} to {new}")
        return True

    def _insert_med(self, name: str):
        dm = self.t["DM"]
        i = self._pick(dm[self._free(dm)])
        if i is None:
            return None
        usubjid = dm.at[i, "USUBJID"]
        enrolled = self.enrolled[usubjid]
        start = enrolled - pd.Timedelta(days=int(self.rng.integers(60, 400)))
        ongoing = self.rng.random() < 0.5
        end = "" if ongoing else iso(enrolled - pd.Timedelta(
            days=int(self.rng.integers(0, PARAMS["R6_lookback_days"] - 4))))
        recid = self._new_row("CM", usubjid, {
            "CMTRT": name, "CMDECOD": "", "CMDOSFRQ": "QD", "CMROUTE": "ORAL",
            "VISITNUM": "1", "VISIT": "SCREENING 1", "CMDTC": dm.at[i, "DMDTC"],
            "CMSTDTC": iso(start), "CMENDTC": end,
        })
        return usubjid, dm.at[i, "SITEID"], recid, iso(start), end

    def r6(self) -> bool:
        """Prohibited medication: an Alzheimer's drug within 30 days before enrollment."""
        n = sum(1 for e in self.log if e["type"] == "R6")
        difficulty = ["generic", "brand", "misspelled"][n % 3]
        name = str(self.rng.choice(AD_MEDS[difficulty]))
        res = self._insert_med(name)
        if res is None:
            return False
        usubjid, siteid, recid, start, end = res
        self._add("R6", usubjid, siteid, [recid],
                  f"inserted {name} ({difficulty}) from {start} to {end or 'ongoing'}, no coded term",
                  difficulty=difficulty)
        return True

    def _raise_lab(self, with_event: bool) -> bool:
        lb, ae = self.t["LB"], self.t["AE"]
        organ = set(ae[ae["AETERM"].str.contains(ORGAN_TERMS)]["USUBJID"])
        test = str(self.rng.choice(list(LAB_EVENT_TERMS)))
        hi = to_num(lb["LBORNRHI"])
        cand = lb[self._free(lb) & (lb["LBTESTCD"] == test) & hi.notna()
                  & to_num(lb["VISITNUM"]).gt(3) & ~lb["USUBJID"].isin(organ)]
        i = self._pick(cand)
        if i is None:
            return False
        mult = self.rng.uniform(*PARAMS["R7_times_upper_limit"])
        value = hi[i] * mult
        new = str(int(round(value))) if test in ("ALT", "AST") else f"{value:.1f}"
        old = lb.at[i, "LBORRES"]
        lb.at[i, "LBORRES"], lb.at[i, "LBNRIND"] = new, "HIGH"
        usubjid, recids = lb.at[i, "USUBJID"], [lb.at[i, "RECID"]]
        detail = (f"{test} at {lb.at[i, 'VISIT']} changed from {old} to {new} "
                  f"{lb.at[i, 'LBORRESU']} (upper limit {lb.at[i, 'LBORNRHI']})")
        if with_event:
            day = lb.at[i, "LBDTC"][:10]
            recids.append(self._new_row("AE", usubjid, {
                "AETERM": LAB_EVENT_TERMS[test], "AEDECOD": "", "AESEV": "MODERATE",
                "AESER": "N", "AEREL": "POSSIBLE", "AEOUT": "NOT RECOVERED/NOT RESOLVED",
                "AEDTC": day, "AESTDTC": day,
            }))
            self._add("HN1", usubjid, lb.at[i, "SITEID"], recids,
                      detail + f"; matching adverse event '{LAB_EVENT_TERMS[test]}' recorded",
                      would_be="R7")
        else:
            self._add("R7", usubjid, lb.at[i, "SITEID"], recids,
                      detail + "; no related adverse event")
        return True

    def r7(self) -> bool:
        """Liver or kidney value above 3x the upper limit with no related adverse event."""
        return self._raise_lab(with_event=False)

    def r8(self) -> bool:
        """Duplicate record: an adverse event entered twice with small differences."""
        ae = self.t["AE"]
        i = self._pick(ae[self._free(ae) & to_dates(ae["AESTDTC"]).notna()])
        if i is None:
            return False
        src = ae.loc[i].to_dict()
        start = to_date(src["AESTDTC"]) + pd.Timedelta(days=int(self.rng.integers(0, 2)))
        copy = {**src, "AETERM": vary_term(src["AETERM"], src["AESEV"]), "AEDECOD": "",
                "AEBODSYS": "", "AESTDTC": iso(min(start, self.cut))}
        recid = self._new_row("AE", src["USUBJID"], copy)
        self._add("R8", src["USUBJID"], src["SITEID"], [src["RECID"], recid],
                  f"copied '{src['AETERM']}' ({src['AESTDTC']}) as '{copy['AETERM']}' "
                  f"({copy['AESTDTC']}), no coded term")
        return True

    def r9(self) -> bool:
        """Unit mix-up: a metric value typed into a field whose unit is pounds or Fahrenheit."""
        vs = self.t["VS"]
        v = to_num(vs["VSORRES"])
        if self.rng.random() < 0.5:
            n = vs[vs["VSTESTCD"] == "WEIGHT"].groupby("USUBJID").size()
            cand = vs[self._free(vs) & (vs["VSTESTCD"] == "WEIGHT") & (vs["VSORRESU"] == "LB")
                      & v.notna() & vs["USUBJID"].isin(n[n >= 3].index)]
            conv = lambda x: f"{x / 2.2046:.1f}"  # noqa: E731
        else:
            cand = vs[self._free(vs) & (vs["VSTESTCD"] == "TEMP") & (vs["VSORRESU"] == "F")
                      & v.gt(90)]
            conv = lambda x: f"{(x - 32) / 1.8:.1f}"  # noqa: E731
        i = self._pick(cand)
        if i is None:
            return False
        old, new = vs.at[i, "VSORRES"], conv(v[i])
        vs.at[i, "VSORRES"] = new
        self._add("R9", vs.at[i, "USUBJID"], vs.at[i, "SITEID"], [vs.at[i, "RECID"]],
                  f"{vs.at[i, 'VSTESTCD']} at {vs.at[i, 'VISIT']} changed from {old} to {new} "
                  f"with unit still {vs.at[i, 'VSORRESU']}")
        return True

    def r10(self) -> bool:
        """Malformed or swapped date: day and month exchanged."""
        if self.rng.random() < 0.5:
            ae = self.t["AE"]
            d = to_dates(ae["AESTDTC"])
            i = self._pick(ae[self._free(ae) & d.notna() & (d.dt.day > 12)])
            if i is None:
                return False
            old = ae.at[i, "AESTDTC"]
            new = f"{old[:4]}-{old[8:10]}-{old[5:7]}"
            ae.at[i, "AESTDTC"] = new
            self._add("R10", ae.at[i, "USUBJID"], ae.at[i, "SITEID"], [ae.at[i, "RECID"]],
                      f"AESTDTC changed from {old} to {new} (impossible month)",
                      difficulty="impossible")
            return True
        sv, vs = self.t["SV"], self.t["VS"]
        d = to_dates(sv["SVSTDTC"])
        has_vs = set(zip(vs["USUBJID"], vs["VISITNUM"]))
        ok = np.array([k in has_vs for k in zip(sv["USUBJID"], sv["VISITNUM"])], dtype=bool)
        i = self._pick(sv[self._free(sv) & d.notna() & (d.dt.day <= 12)
                          & (d.dt.day != d.dt.month) & ok])
        if i is None:
            return False
        old = sv.at[i, "SVSTDTC"]
        new = f"{old[:4]}-{old[8:10]}-{old[5:7]}"
        m = (vs["USUBJID"] == sv.at[i, "USUBJID"]) & (vs["VISITNUM"] == sv.at[i, "VISITNUM"])
        vs.loc[m, "VSDTC"] = new
        self._add("R10", sv.at[i, "USUBJID"], sv.at[i, "SITEID"],
                  list(vs.loc[m, "RECID"]) + [sv.at[i, "RECID"]],
                  f"vital-sign date at {sv.at[i, 'VISIT']} changed from {old} to {new} "
                  f"(day and month swapped); visit date unchanged",
                  difficulty="swapped", visitnum=sv.at[i, "VISITNUM"])
        return True

    def r11(self) -> bool:
        """Transposed digits in a vital sign."""
        vs = self.t["VS"]
        cand = vs[self._free(vs) & vs["VSTESTCD"].isin(["SYSBP", "DIABP", "PULSE"])
                  & vs["VSORRES"].str.fullmatch(r"\d{2,3}")]
        for i in self.rng.permutation(cand.index)[:200]:
            old = vs.at[i, "VSORRES"]
            swaps = {old[1] + old[0] + old[2:], old[0] + old[2] + old[1] if len(old) == 3 else old}
            swaps = [s for s in swaps if s != old and not s.startswith("0")
                     and abs(int(s) - int(old)) / int(old) >= PARAMS["R11_min_relative_change"]]
            if not swaps:
                continue
            new = str(self.rng.choice(sorted(swaps)))
            vs.at[i, "VSORRES"] = new
            self._add("R11", vs.at[i, "USUBJID"], vs.at[i, "SITEID"], [vs.at[i, "RECID"]],
                      f"{vs.at[i, 'VSTESTCD']} at {vs.at[i, 'VISIT']} changed from {old} to {new}")
            return True
        return False

    def r12(self) -> bool:
        """Missing visit page: all vital signs deleted for a visit that took place."""
        sv, vs = self.t["SV"], self.t["VS"]
        has_vs = set(zip(vs["USUBJID"], vs["VISITNUM"]))
        ok = np.array([k in has_vs for k in zip(sv["USUBJID"], sv["VISITNUM"])], dtype=bool)
        i = self._pick(sv[self._free(sv) & sv["VISITNUM"].isin(CLINIC_VISITS) & ok])
        if i is None:
            return False
        m = (vs["USUBJID"] == sv.at[i, "USUBJID"]) & (vs["VISITNUM"] == sv.at[i, "VISITNUM"])
        self.t["VS"] = vs[~m].reset_index(drop=True)
        self._add("R12", sv.at[i, "USUBJID"], sv.at[i, "SITEID"], [sv.at[i, "RECID"]],
                  f"deleted {int(m.sum())} vital-sign rows for {sv.at[i, 'VISIT']} "
                  f"on {sv.at[i, 'SVSTDTC']}", visitnum=sv.at[i, "VISITNUM"])
        return True

    # -- hard negatives --------------------------------------------------------
    def hn1(self) -> bool:
        """High liver or kidney value WITH a matching adverse event: not an issue."""
        return self._raise_lab(with_event=True)

    def hn2(self) -> bool:
        """A medication whose name resembles an Alzheimer's drug but is not one."""
        name = str(self.rng.choice(LOOKALIKE_MEDS))
        res = self._insert_med(name)
        if res is None:
            return False
        usubjid, siteid, recid, start, end = res
        self._add("HN2", usubjid, siteid, [recid],
                  f"inserted look-alike {name} from {start} to {end or 'ongoing'}", would_be="R6")
        return True

    # -- site-level signals ----------------------------------------------------
    def eligible_sites(self) -> list[str]:
        n = self.t["DM"]["SITEID"].value_counts()
        return sorted(n[n >= PARAMS["min_subjects_for_site_signal"]].index)

    def s1(self, site: str) -> None:
        """Under-reported adverse events: delete half or three quarters of a site's events."""
        ae = self.t["AE"]
        share = float(self.rng.choice(PARAMS["S1_share_deleted"]))
        idx = ae.index[ae["SITEID"] == site]
        drop = self.rng.choice(idx, size=int(round(len(idx) * share)), replace=False)
        self.t["AE"] = ae.drop(index=drop).reset_index(drop=True)
        self.blocked_sites.add(site)
        self._add("S1", None, site, [f"SITE:{site}"],
                  f"deleted {len(drop)} of {len(idx)} adverse events ({share:.0%})",
                  level="site", difficulty=f"{share:.0%}")

    def s2(self, site: str) -> None:
        """Fabricated vital signs: low-variance, rounded blood pressure at one site."""
        vs = self.t["VS"]
        for test, centre, spread in (("SYSBP", 120, 2), ("DIABP", 80, 1)):
            m = (vs["SITEID"] == site) & (vs["VSTESTCD"] == test)
            vals = centre + 5 * self.rng.integers(-spread, spread + 1, size=int(m.sum()))
            vs.loc[m, "VSORRES"] = vals.astype(str)
        self.blocked_sites.add(site)
        self._add("S2", None, site, [f"SITE:{site}"],
                  "blood pressure replaced with rounded, low-variance values", level="site")

    def s3(self, site: str) -> None:
        """Late data entry (simulated operational layer)."""
        med = self._randint(PARAMS["S3_entry_delay_median_days"])
        self.op_overrides.setdefault(site, {})["delay_median_days"] = med
        self._add("S3", None, site, [f"SITE:{site}"],
                  f"entry delay median set to {med} days", level="site")

    def s4(self, site: str) -> None:
        """Query burden (simulated operational layer)."""
        o = self.op_overrides.setdefault(site, {})
        o["query_rate_multiplier"] = PARAMS["S4_query_rate_multiplier"]
        o["response_median_days"] = PARAMS["S4_response_median_days"]
        self._add("S4", None, site, [f"SITE:{site}"],
                  f"query rate x{PARAMS['S4_query_rate_multiplier']:g}, response median "
                  f"{PARAMS['S4_response_median_days']} days", level="site")

    def s5(self, site: str) -> None:
        """Late edits to eligibility and vital-sign values (simulated operational layer)."""
        share = float(self.rng.uniform(*PARAMS["S5_late_edit_share"]))
        self.op_overrides.setdefault(site, {})["late_edit_share"] = share
        self._add("S5", None, site, [f"SITE:{site}"],
                  f"late edits (>30 days after entry) on {share:.0%} of eligibility and "
                  f"vital-sign forms", level="site")


def inject(snap: Snapshot, seed: int, clean: bool = False) -> tuple[list[dict], dict]:
    """Inject one case into `snap` in place.

    Returns (injection log, operational overrides per site). With `clean=True`
    only hard negatives are injected (a clean control case).
    """
    inj = Injector(snap, seed)
    rng = inj.rng

    if not clean:
        n_site = inj._randint(PARAMS["site_signals_per_case"])
        sites = inj.eligible_sites()
        n_site = min(n_site, len(sites))
        for site, kind in zip(rng.choice(sites, size=n_site, replace=False),
                              rng.choice(SITE_TYPES, size=n_site, replace=False)):
            getattr(inj, kind.lower())(str(site))

        n_rec = inj._randint(PARAMS["record_errors_per_case"])
        extra = rng.choice(RECORD_TYPES, size=n_rec - len(RECORD_TYPES), replace=True)
        for kind in RECORD_TYPES + list(extra):
            getattr(inj, kind.lower())()  # a type with no eligible record is skipped

    for kind, n in PARAMS["hard_negatives_per_case"].items():
        for _ in range(n):
            getattr(inj, kind.lower())()

    snap.invalidate()
    return inj.log, inj.op_overrides
