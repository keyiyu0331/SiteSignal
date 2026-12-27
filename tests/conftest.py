"""A tiny hand-built study used by the unit tests (no download, no LLM)."""
import pandas as pd
import pytest

from sitesignal.data.load import add_recid
from sitesignal.data.snapshot import Snapshot

SUBJECTS = ["01-701-0001", "01-701-0002", "01-702-0003"]
VISITS = [("1", "SCREENING 1", -7), ("3", "BASELINE", 1), ("4", "WEEK 2", 14), ("5", "WEEK 4", 28),
          ("7", "WEEK 6", 42), ("8", "WEEK 8", 56), ("9", "WEEK 12", 84)]


def _df(dom, rows):
    df = pd.DataFrame(rows).astype(str)
    return add_recid(dom, df)


def build_tables() -> dict:
    base = pd.Timestamp("2013-01-10")
    dm, sv, vs, lb, ex = [], [], [], [], []
    seq = 0
    for u in SUBJECTS:
        site = u.split("-")[1]
        dm.append(dict(USUBJID=u, SITEID=site, AGE="70", SEX="F", DMDTC="2013-01-03", RFSTDTC="2013-01-10"))
        ex.append(dict(USUBJID=u, SITEID=site, EXSEQ="1", VISITNUM="3", VISIT="BASELINE",
                       EXSTDTC="2013-01-10", EXENDTC="2013-04-03"))
        for vn, name, day in VISITS:
            date = (base + pd.Timedelta(days=day - 1 if day > 0 else day)).strftime("%Y-%m-%d")
            sv.append(dict(USUBJID=u, SITEID=site, VISITNUM=vn, VISIT=name, VISITDY=str(day),
                           SVSTDTC=date, SVENDTC=date))
            for test, name2, val, unit in (("SYSBP", "Systolic Blood Pressure", 120 + int(vn), "mmHg"),
                                           ("WEIGHT", "Weight", 150 + int(vn) % 3, "LB"),
                                           ("TEMP", "Temperature", 98.2, "F")):
                seq += 1
                vs.append(dict(USUBJID=u, SITEID=site, VSSEQ=str(seq), VSTESTCD=test, VSTEST=name2,
                               VSORRES=str(val), VSORRESU=unit, VISITNUM=vn, VISIT=name, VSDTC=date))
            seq += 1
            lb.append(dict(USUBJID=u, SITEID=site, LBSEQ=str(seq), LBTESTCD="ALT",
                           LBTEST="Alanine Aminotransferase", LBORRES="20", LBORRESU="U/L",
                           LBORNRLO="6", LBORNRHI="34", LBNRIND="NORMAL", VISITNUM=vn, VISIT=name,
                           LBDTC=date + "T09:00"))
    u = SUBJECTS[0]
    ae = [dict(USUBJID=u, SITEID="701", AESEQ="1", AETERM="HEADACHE", AEDECOD="HEADACHE", AESEV="MILD",
               AEDTC="2013-02-01", AESTDTC="2013-02-01", AEENDTC="2013-02-03")]
    cm = [dict(USUBJID=u, SITEID="701", CMSEQ="1", CMTRT="ASPIRIN", CMDECOD="ACETYLSALICYLIC ACID", CMROUTE="ORAL",
               CMDTC="2013-01-03", CMSTDTC="2010", CMENDTC="")]
    ds = [dict(USUBJID=u, SITEID="701", DSSEQ="1", DSTERM="PROTOCOL COMPLETED", DSDECOD="COMPLETED",
               DSSTDTC="2013-04-03")]
    mh = [dict(USUBJID=u, SITEID="701", MHSEQ="1", MHTERM="X", MHDECOD="HYPERTENSION", MHDTC="2013-01-03",
               MHSTDTC="2005")]
    return {"DM": _df("DM", dm), "AE": _df("AE", ae), "CM": _df("CM", cm), "EX": _df("EX", ex),
            "LB": _df("LB", lb), "VS": _df("VS", vs), "SV": _df("SV", sv), "DS": _df("DS", ds),
            "MH": _df("MH", mh)}


@pytest.fixture
def snap() -> Snapshot:
    return Snapshot(pd.Timestamp("2013-06-30"), build_tables())


def add_row(snap: Snapshot, dom: str, **values) -> str:
    df = snap.tables[dom]
    row = {c: "" for c in df.columns} | {k: str(v) for k, v in values.items()}
    row[dom + "SEQ"] = str(len(df) + 1000)
    row["RECID"] = f"{dom}:{row['USUBJID']}:{row[dom + 'SEQ']}"
    snap.tables[dom] = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
    snap.invalidate()
    return row["RECID"]


def set_value(snap: Snapshot, dom: str, mask, col: str, value: str) -> None:
    snap.tables[dom].loc[mask, col] = value
    snap.invalidate()
