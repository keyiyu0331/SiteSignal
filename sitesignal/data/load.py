"""Load the public CDISC pilot study (CDISCPILOT01) SDTM tables.

Every value is kept as a string, the way a site would have typed it. Numeric and
date parsing happens in the checks, so that malformed entries survive loading.
"""
from __future__ import annotations

import os
import urllib.request
from pathlib import Path

import pandas as pd

PILOT_COMMIT = "667511d4b183871d74392ba691c935c38d431d39"
PILOT_BASE = (
    "https://raw.githubusercontent.com/cdisc-org/sdtm-adam-pilot-project/"
    f"{PILOT_COMMIT}/updated-pilot-submission-package/900172/m5/"
)
SDTM_PATH = "datasets/cdiscpilot01/tabulations/sdtm/"
CSR_PATH = "53-clin-stud-rep/535-rep-effic-safety-stud/5351-stud-rep-contr/cdiscpilot01/cdiscpilot01.pdf"

DOMAINS = ["DM", "AE", "CM", "EX", "LB", "VS", "SV", "DS", "MH"]

# Columns kept per domain. Treatment arm and dose are left out on purpose: the
# study is blinded while it runs, and a central monitor does not see them.
COLUMNS = {
    "DM": ["USUBJID", "SUBJID", "SITEID", "AGE", "SEX", "RACE", "DMDTC", "RFSTDTC"],
    "AE": ["USUBJID", "AESEQ", "AETERM", "AEDECOD", "AEBODSYS", "AESEV", "AESER", "AEREL",
           "AEOUT", "AEDTC", "AESTDTC", "AEENDTC"],
    "CM": ["USUBJID", "CMSEQ", "CMSPID", "CMTRT", "CMDECOD", "CMDOSE", "CMDOSU", "CMDOSFRQ",
           "CMROUTE", "VISITNUM", "VISIT", "CMDTC", "CMSTDTC", "CMENDTC"],
    "EX": ["USUBJID", "EXSEQ", "VISITNUM", "VISIT", "EXSTDTC", "EXENDTC"],
    "LB": ["USUBJID", "LBSEQ", "LBTESTCD", "LBTEST", "LBORRES", "LBORRESU", "LBORNRLO",
           "LBORNRHI", "LBNRIND", "VISITNUM", "VISIT", "LBDTC"],
    "VS": ["USUBJID", "VSSEQ", "VSTESTCD", "VSTEST", "VSPOS", "VSTPT", "VSORRES", "VSORRESU",
           "VISITNUM", "VISIT", "VSDTC"],
    "SV": ["USUBJID", "VISITNUM", "VISIT", "VISITDY", "SVSTDTC", "SVENDTC"],
    "DS": ["USUBJID", "DSSEQ", "DSTERM", "DSDECOD", "VISITNUM", "VISIT", "DSSTDTC"],
    "MH": ["USUBJID", "MHSEQ", "MHTERM", "MHDECOD", "MHCAT", "MHBODSYS", "MHDTC", "MHSTDTC"],
}

# Chemistry and haematology tests kept from LB (safety labs a monitor reviews).
LB_TESTS = ["ALT", "AST", "BILI", "ALP", "GGT", "CREAT", "BUN", "GLUC", "K", "SODIUM", "HGB",
            "WBC", "PLAT"]


def default_cache_dir() -> Path:
    return Path(os.environ.get("SITESIGNAL_CACHE", "data_cache"))


def _fetch(rel_path: str, cache_dir: Path) -> Path:
    """Return a local path for a pilot file, downloading it once if needed.

    Set SITESIGNAL_PILOT_DIR to a local clone of the pilot repository's
    `updated-pilot-submission-package/900172/m5` folder to skip the download.
    """
    local = os.environ.get("SITESIGNAL_PILOT_DIR")
    if local and (Path(local) / rel_path).exists():
        return Path(local) / rel_path
    dest = cache_dir / "pilot" / Path(rel_path).name
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        urllib.request.urlretrieve(PILOT_BASE + rel_path, tmp)
        tmp.rename(dest)
    return dest


def csr_pdf(cache_dir: Path | None = None) -> Path:
    return _fetch(CSR_PATH, cache_dir or default_cache_dir())


def _fmt(v) -> str:
    """Render one XPT cell as the string a site would have entered."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    if isinstance(v, float):
        if abs(v) < 1e-70:  # SAS transport encoding of zero
            return "0"
        return str(int(v)) if v == int(v) else repr(round(v, 6))
    return str(v).strip()


def add_recid(domain: str, df: pd.DataFrame) -> pd.DataFrame:
    """Give every row a stable record ID that findings can cite."""
    if domain == "DM":
        rec = "DM:" + df["USUBJID"]
    elif domain == "SV":
        rec = "SV:" + df["USUBJID"] + ":" + df["VISITNUM"]
    else:
        rec = domain + ":" + df["USUBJID"] + ":" + df[domain + "SEQ"]
    out = df.copy()
    out.insert(0, "RECID", rec)
    return out


def load_pilot(cache_dir: Path | None = None) -> dict[str, pd.DataFrame]:
    """Read the nine domains for the 254 randomized subjects as all-string tables."""
    cache_dir = cache_dir or default_cache_dir()
    raw = {}
    for dom in DOMAINS:
        path = _fetch(f"{SDTM_PATH}{dom.lower()}.xpt", cache_dir)
        raw[dom] = pd.read_sas(path, format="xport", encoding="latin-1")

    dm = raw["DM"]
    dm = dm[dm["ARMCD"].astype(str).str.strip() != "Scrnfail"]
    subjects = set(dm["USUBJID"].astype(str).str.strip())

    tables: dict[str, pd.DataFrame] = {}
    for dom in DOMAINS:
        df = raw[dom]
        if dom == "DS":
            df = df[df["DSCAT"].astype(str).str.strip() == "DISPOSITION EVENT"]
        if dom == "LB":
            df = df[df["LBTESTCD"].astype(str).str.strip().isin(LB_TESTS)]
        df = df[COLUMNS[dom]].map(_fmt)
        df = df[df["USUBJID"].isin(subjects)].reset_index(drop=True)
        tables[dom] = df

    site = tables["DM"].set_index("USUBJID")["SITEID"]
    for dom in DOMAINS:
        df = tables[dom]
        if dom != "DM":
            df.insert(1, "SITEID", df["USUBJID"].map(site))
        tables[dom] = add_recid(dom, df)
    return tables
