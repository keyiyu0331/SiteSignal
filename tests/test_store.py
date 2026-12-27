import sqlite3

import pytest

from sitesignal.grouping import make_group
from sitesignal.pipeline import rule_finding
from sitesignal.store import OldRunError, Store
from tests.test_grouping import flag, r4


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "s.db")


def test_group_round_trip(store):
    a, b = make_group("patient", [r4("A", 3, 7)]), make_group("patient", [r4("B", 9, 13)])
    store.save_group(a), store.save_group(b)
    assert store.groups() == [b, a] and store.group(a.id) == a       # highest priority first
    store.delete_group(a.id)
    assert store.groups() == [b] and store.group(a.id) is None


def test_old_database_is_refused_and_left_unchanged(tmp_path):
    p = tmp_path / "old.db"
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE findings (id TEXT PRIMARY KEY, body TEXT)")
    db.commit(), db.close()
    before = p.read_bytes()
    with pytest.raises(OldRunError):
        Store(p)
    assert p.read_bytes() == before


def test_a_current_database_opens_again(store):
    store.set_meta(a=1)
    assert Store(store.path).meta() == {"a": 1}


def test_results_survive_clear_findings(store):
    store.save_group(make_group("patient", [r4("A", 3, 7)]))
    store.save_result("k", {"x": 1})
    store.separate(["R4-1"], "K. Yu")
    store.clear_findings()
    assert store.groups() == [] and store.result("k") == {"x": 1} and store.separated() == {"R4-1"}
    assert store.result("other") is None


def test_recorded_is_refused_for_a_non_visit_flag(store):
    visit, lab = r4("A", 3, 7), flag("R7", "A")
    store.save_finding(rule_finding(visit)), store.save_finding(rule_finding(lab))
    store.decide(visit.id, "recorded", "K. Yu", method="bulk: small deviations")
    assert store.finding(visit.id).status == "recorded"
    assert store.decisions()[0]["method"] == "bulk: small deviations"
    with pytest.raises(ValueError):
        store.decide(lab.id, "recorded", "K. Yu")
    assert len(store.decisions()) == 1


def test_import_carries_decisions_and_separations_once(store, tmp_path):
    new = Store(tmp_path / "new.db")
    store.decide("R4-1", "accepted", "K. Yu", query_text="q", query_id="Q-1")
    store.separate(["R4-2"], "K. Yu")
    new.import_decisions(store), new.import_decisions(store)
    [d] = new.decisions()
    assert (d["finding_id"], d["decision"], d["carried"], d["reviewer"]) == ("R4-1", "accepted", 1, "K. Yu")
    assert d["decided_at"] == store.decisions()[0]["decided_at"] and new.separated() == {"R4-2"}


def test_import_does_not_override_a_reopened_flag(store, tmp_path):
    new = Store(tmp_path / "new.db")
    store.decide("R4-1", "rejected", "K. Yu", reason="x")
    new.import_decisions(store)
    new.decide("R4-1", "reopened", "K. Yu")
    new.import_decisions(store)
    assert new.latest_decisions() == {}
