"""Small shared helpers: date and number parsing that tolerate raw entries."""
from __future__ import annotations

import re

import pandas as pd

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


def to_date(s) -> pd.Timestamp:
    """Parse a full ISO date (time part ignored). Partial, blank or impossible -> NaT."""
    if not isinstance(s, str):
        return pd.NaT
    m = _ISO.match(s)
    if not m:
        return pd.NaT
    try:
        return pd.Timestamp(year=int(m[1]), month=int(m[2]), day=int(m[3]))
    except ValueError:
        return pd.NaT


def to_dates(col: pd.Series) -> pd.Series:
    return col.map(to_date)


def is_malformed_date(s: str) -> bool:
    """True for a non-blank value that looks like a full date but is not a real one.

    Partial dates (YYYY or YYYY-MM) are allowed entries and are not malformed.
    """
    if not s:
        return False
    if re.fullmatch(r"\d{4}(-\d{2})?", s):
        if len(s) == 7:
            return not 1 <= int(s[5:7]) <= 12
        return False
    return pd.isna(to_date(s))


def to_num(col: pd.Series) -> pd.Series:
    return pd.to_numeric(col, errors="coerce")


def iso(ts) -> str:
    return "" if pd.isna(ts) else pd.Timestamp(ts).strftime("%Y-%m-%d")
