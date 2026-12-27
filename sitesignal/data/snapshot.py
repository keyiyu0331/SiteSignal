"""Cut the finished study into a snapshot as it would have looked on a given date."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from sitesignal.util import to_dates

STUDY_START = pd.Timestamp("2012-07-06")  # first screening visit in the pilot data
CODING_LAG_DAYS = 30     # records collected this recently may not be coded yet
CODING_LAG_SHARE = 0.5   # share of those recent records left uncoded

OP_TABLES = ["ENTRY", "QUERY", "AUDIT"]


def cut_date_for_month(month: int) -> pd.Timestamp:
    return STUDY_START + pd.DateOffset(months=month)


@dataclass
class Snapshot:
    """Clinical tables plus the (simulated) operational tables for one cut date."""

    cut_date: pd.Timestamp
    tables: dict[str, pd.DataFrame]
    meta: dict = field(default_factory=dict)
    _index: dict | None = field(default=None, repr=False)

    def __getitem__(self, name: str) -> pd.DataFrame:
        return self.tables[name]

    # -- record lookup, used by the citation check and to show evidence ---------
    def record(self, recid: str) -> dict | None:
        if self._index is None:
            self._index = {}
            for name, df in self.tables.items():
                if "RECID" in df.columns:
                    for row in df.to_dict("records"):
                        self._index[row["RECID"]] = {"TABLE": name, **row}
        return self._index.get(recid)

    def invalidate(self) -> None:
        self._index = None

    # -- persistence -----------------------------------------------------------
    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for name, df in self.tables.items():
            df.to_csv(folder / f"{name}.csv", index=False)
        meta = {"cut_date": self.cut_date.strftime("%Y-%m-%d"), **self.meta}
        (folder / "meta.json").write_text(json.dumps(meta, indent=2))

    @classmethod
    def load(cls, folder: Path) -> "Snapshot":
        meta = json.loads((folder / "meta.json").read_text())
        tables = {
            p.stem: pd.read_csv(p, dtype=str, keep_default_na=False)
            for p in sorted(folder.glob("*.csv"))
        }
        return cls(pd.Timestamp(meta.pop("cut_date")), tables, meta)


def cut(full: dict[str, pd.DataFrame], cut_date: pd.Timestamp, seed: int) -> Snapshot:
    """Return the study as of `cut_date`.

    - Subjects not yet randomized are left out.
    - Records collected after the cut are removed.
    - End dates after the cut are blanked (the event is still ongoing).
    - A share of the most recent adverse-event and medication records lose their
      coded term, because coding lags entry in a live study.
    """
    rng = np.random.default_rng(seed)
    t = {k: v.copy() for k, v in full.items()}

    dm = t["DM"]
    dm = dm[to_dates(dm["RFSTDTC"]) <= cut_date].reset_index(drop=True)
    subjects = set(dm["USUBJID"])
    t["DM"] = dm

    collected = {"AE": "AEDTC", "CM": "CMDTC", "EX": "EXSTDTC", "LB": "LBDTC", "VS": "VSDTC",
                 "SV": "SVSTDTC", "DS": "DSSTDTC", "MH": "MHDTC"}
    for dom, col in collected.items():
        df = t[dom]
        keep = df["USUBJID"].isin(subjects) & (to_dates(df[col]) <= cut_date)
        t[dom] = df[keep].reset_index(drop=True)

    # The pilot CRF re-collects ongoing medications and adverse events at every visit,
    # which gives several rows for one medication or event. A snapshot holds one record
    # per medication or event, in its latest collected state.
    for dom, key in (("CM", ["USUBJID", "CMSPID", "CMTRT", "CMSTDTC"]),
                     ("AE", ["USUBJID", "AETERM", "AESTDTC"])):
        df = t[dom]
        df = df.assign(_d=to_dates(df[dom + "DTC"]), _n=range(len(df))).sort_values(["USUBJID", "_d", "_n"])
        df = df.drop_duplicates(key, keep="last").sort_values("_n")
        t[dom] = df.drop(columns=["_d", "_n"]).reset_index(drop=True)

    for dom, end in {"AE": "AEENDTC", "CM": "CMENDTC", "EX": "EXENDTC", "SV": "SVENDTC"}.items():
        df = t[dom]
        after = to_dates(df[end]) > cut_date
        df.loc[after, end] = ""
        if dom == "AE":
            df.loc[after, "AEOUT"] = "NOT RECOVERED/NOT RESOLVED"

    for dom, coded in {"AE": "AEDECOD", "CM": "CMDECOD"}.items():
        df = t[dom]
        recent = to_dates(df[collected[dom]]) > cut_date - pd.Timedelta(days=CODING_LAG_DAYS)
        lag = recent & (rng.random(len(df)) < CODING_LAG_SHARE)
        df.loc[lag, coded] = ""
        if dom == "AE":
            df.loc[lag, "AEBODSYS"] = ""

    # In the pilot data most medications carry the placeholder "UNCODED".
    t["CM"]["CMDECOD"] = t["CM"]["CMDECOD"].replace("UNCODED", "")
    return Snapshot(cut_date, t, {"cut_seed": seed})
