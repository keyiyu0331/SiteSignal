"""Build one evaluation case: a clean snapshot, an injected snapshot and its log."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pandas as pd

from sitesignal.data import inject as inj
from sitesignal.data import oplayer
from sitesignal.data.snapshot import Snapshot, cut, cut_date_for_month


def build_case(full: dict[str, pd.DataFrame], cut_month: int, seed: int, out: Path,
               clean_control: bool = False) -> dict:
    """Write `out/clean`, `out/data` and `out/injection_log.json`; return a summary.

    `clean` is the snapshot before injection. It is used only to list the issues
    that already exist in the pilot data, which are excluded from scoring.
    """
    cut_date = cut_date_for_month(cut_month)
    clean = cut(full, cut_date, seed)
    snap = Snapshot(clean.cut_date, copy.deepcopy(clean.tables), dict(clean.meta))

    oplayer.generate(clean, seed)
    clean.save(out / "clean")

    log, overrides = inj.inject(snap, seed, clean=clean_control)
    oplayer.generate(snap, seed, overrides)
    snap.meta.update({"cut_month": cut_month, "seed": seed, "clean_control": clean_control})
    snap.save(out / "data")

    (out / "injection_log.json").write_text(json.dumps({
        "cut_month": cut_month, "cut_date": cut_date.strftime("%Y-%m-%d"), "seed": seed,
        "clean_control": clean_control, "params": inj.PARAMS, "entries": log,
    }, indent=2))
    return {"subjects": len(snap["DM"]), "sites": snap["DM"]["SITEID"].nunique(),
            "entries": log}
