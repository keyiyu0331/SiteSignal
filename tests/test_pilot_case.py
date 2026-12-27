"""End-to-end check of the data layer and the rules on the real pilot data.

Skipped when the pilot data is not available locally (no download in tests).
"""
import os
from pathlib import Path

import pytest

from sitesignal.checks.registry import builtin_checks, reference_protocol_checks, run_checks
from sitesignal.data.load import default_cache_dir
from sitesignal.data.snapshot import Snapshot

HAVE_DATA = bool(os.environ.get("SITESIGNAL_PILOT_DIR")) or (default_cache_dir() / "pilot" / "dm.xpt").exists()
pytestmark = pytest.mark.skipif(not HAVE_DATA, reason="pilot data not downloaded")


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    from sitesignal.data.case import build_case
    from sitesignal.data.load import load_pilot
    out = tmp_path_factory.mktemp("case")
    info = build_case(load_pilot(), 18, 1, out)
    return out, info["entries"]


def test_case_is_reproducible(case, tmp_path):
    from sitesignal.data.case import build_case
    from sitesignal.data.load import load_pilot
    again = build_case(load_pilot(), 18, 1, tmp_path)["entries"]
    assert again == case[1]


def test_snapshot_has_no_records_after_the_cut(case):
    snap = Snapshot.load(case[0] / "clean")
    cut = snap.cut_date.strftime("%Y-%m-%d")
    assert snap["SV"]["SVSTDTC"].max() <= cut and snap["AE"]["AEDTC"].max() <= cut
    assert (snap["AE"]["AEENDTC"] <= cut).all()


def test_rules_raise_every_injected_error_type(case):
    out, log = case
    snap = Snapshot.load(out / "data")
    cands = run_checks(snap, builtin_checks() + reference_protocol_checks())
    by_type = {}
    for c in cands:
        by_type.setdefault(c.error_type, set()).update(c.recids)
    missed = [e["id"] for e in log if not e["negative"] and e["type"] != "R11"
              and not set(e["recids"]) & by_type.get(e["type"], set())]
    assert missed == []
