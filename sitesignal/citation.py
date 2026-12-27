"""Step 3b: every record an LLM cites must exist and hold the stated value. Code only."""
from __future__ import annotations

import re

from sitesignal.data.snapshot import Snapshot
from sitesignal.schemas import Citation

# Anything shaped like one of our record IDs, e.g. AE:01-701-1015:3, DM:01-701-1015, SITE:701.
RECID_PATTERN = re.compile(
    r"\b(?:(?:AE|CM|EX|LB|VS|DS|MH|SV):\d{2}-\d{3}-\d{4}:[\d.]+|DM:\d{2}-\d{3}-\d{4}|SITE:\d{3}"
    r"|ENTRY:[A-Z]+:[\w.:-]+|QUERY:\d{5}|AUDIT:\d{5})")


def _same(stated: str, actual: str) -> bool:
    a, b = stated.strip(), str(actual).strip()
    if a.casefold() == b.casefold():
        return True
    try:
        return abs(float(a) - float(b)) < 1e-9
    except ValueError:
        return False


def check_citations(snap: Snapshot, citations: list[Citation], texts: tuple[str, ...] = (),
                    require_one: bool = True) -> list[str]:
    """Return a list of problems; empty means every citation is confirmed.

    Also scans free text (explanation, query) for record IDs and confirms they exist,
    so that an invented ID cannot reach the reviewer in prose either.
    """
    errors = []
    if require_one and not citations:
        errors.append("No citation given; cite at least one record field.")
    for c in citations:
        rec = snap.record(c.recid)
        if rec is None:
            errors.append(f"Record {c.recid} does not exist.")
        elif c.field not in rec:
            errors.append(f"Record {c.recid} has no field {c.field}.")
        elif not _same(c.value, rec[c.field]):
            errors.append(f"{c.recid}.{c.field} is '{rec[c.field]}', not '{c.value}'.")
    for text in texts:
        for recid in set(RECID_PATTERN.findall(text or "")):
            if snap.record(recid.rstrip(".:")) is None:
                errors.append(f"Record {recid} mentioned in the text does not exist.")
    return errors
