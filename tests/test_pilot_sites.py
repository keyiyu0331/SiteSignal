"""The site visit pattern on the real pilot data (skipped when it is not available)."""
import pytest

from sitesignal.checks.registry import builtin_checks, reference_protocol_checks, run_checks
from sitesignal.data.snapshot import Snapshot
from tests.test_pilot_case import HAVE_DATA

pytestmark = pytest.mark.skipif(not HAVE_DATA, reason="pilot data not downloaded")


def test_site_pattern_on_the_pilot(tmp_path):
    from sitesignal.data.case import build_case
    from sitesignal.data.load import load_pilot
    full = load_pilot()
    checks = [c for c in builtin_checks() + reference_protocol_checks() if c.error_type in ("R4", "S6")]
    for month, seed, sites in ((18, 1, {"716"}), (24, 2, {"705", "708", "714", "716"})):
        out = tmp_path / str(month)
        build_case(full, month, seed, out)
        cands = run_checks(Snapshot.load(out / "data"), checks)
        assert {c.siteid for c in cands if c.error_type == "S6"} == sites
