import os
import sqlite3
from pathlib import Path

import pytest

from sitesignal import review
from sitesignal.llm.client import ReplayLLM
from sitesignal.workspace import Workspace, default_run_dir
from tests.test_pipeline import U, critic, judged, move_visit, redrafted


@pytest.fixture
def study(snap, tmp_path, monkeypatch):
    """A snapshot folder with subject U 10 days late at Week 2 and Week 4."""
    move_visit(snap, U, "4", "2013-02-02"), move_visit(snap, U, "5", "2013-02-16")
    snap.save(tmp_path / "snapshots" / "tiny" / "data")
    monkeypatch.chdir(tmp_path)
    return tmp_path / "snapshots" / "tiny"


def open_ws(study, run_dir=None):
    ws = Workspace(study, run_dir)
    ws.use_reference_protocol_checks()
    return ws


def old_run(folder: Path):
    folder.mkdir(parents=True)
    db = sqlite3.connect(folder / "sitesignal.db")
    db.execute("CREATE TABLE findings (id TEXT)"), db.commit(), db.close()


def test_old_run_is_left_alone_and_a_new_folder_is_used(study):
    assert default_run_dir(study) == Path("runs/tiny")
    assert not os.path.exists("runs/tiny")                       # looking creates nothing
    old_run(Path("runs/tiny"))
    before = Path("runs/tiny/sitesignal.db").read_bytes()
    ws = open_ws(study)
    assert (ws.run_dir, ws.old_run_dir) == (Path("runs/tiny-v2"), Path("runs/tiny"))
    assert Path("runs/tiny/sitesignal.db").read_bytes() == before
    assert default_run_dir(study) == Path("runs/tiny-v2")        # and stays there


def test_a_new_run_has_no_old_run_dir(study):
    assert open_ws(study).old_run_dir is None


def test_preview_counts_groups_and_makes_no_call(study):
    ws = open_ws(study)
    p = ws.preview()
    assert (p.flags, p.groups, p.llm_groups) == (2, 1, 1) and 0 < p.dollars < 1
    assert ws.store.findings() == [] and ws.store.usage()["calls"] == 0


def test_preview_is_free_after_a_run(study):
    ws = open_ws(study)
    ws.run(ReplayLLM({"judge": [judged("record", "record")]}), workers=1)
    p = ws.preview()
    assert (p.groups, p.llm_groups, p.dollars) == (1, 0, 0)


def test_month_12_decision_holds_at_month_24(study, tmp_path):
    m12, m18, m24 = (open_ws(study, tmp_path / m) for m in ("m12", "m18", "m24"))
    m12.run(None)
    [g] = m12.store.groups()
    review.close(m12.store, g.id, [g.flag_ids[0]], "checked with the site", "K. Yu")
    m18.run(None, previous=m12.store)
    fs = m24.run(None, previous=m18.store)
    assert sorted((f.candidate.id == g.flag_ids[0], f.status) for f in fs) == [(False, "open"), (True, "suppressed")]


def test_ask_llm_updates_a_separated_group(study):
    ws = open_ws(study)
    ws.run(None)
    [g] = ws.store.groups()
    review.close(ws.store, g.id, [g.flag_ids[1]], "done", "K. Yu")
    [sep] = review.separate(ws.store, [g.flag_ids[0]], "K. Yu")
    new = ws.ask_llm(ReplayLLM({"judge": [judged("ask")], "critic": [critic(F1="keep")]}), sep.id)
    assert (new.id, new.kind, new.explained_by) == (sep.id, "separated", "llm") and ws.store.group(sep.id) == new
    assert ws.store.finding(g.flag_ids[0]).answer == "ask"


def test_ask_llm_leaves_decided_flags_alone(study):
    ws = open_ws(study)
    ws.run(None)
    [g] = ws.store.groups()
    review.close(ws.store, g.id, [g.flag_ids[0]], "done", "K. Yu")
    llm = ReplayLLM({"judge": [judged("record")]})
    new = ws.ask_llm(llm, g.id)
    assert len(llm.calls[0]["input"]["flags"]) == 1 and llm.calls[0]["input"]["earlier_decisions"]
    assert new.flag_ids == g.flag_ids and ws.store.finding(g.flag_ids[0]).status == "rejected"


def test_redraft_is_saved(study):
    ws = open_ws(study)
    ws.run(None)
    [g] = ws.store.groups()
    new = ws.redraft(ReplayLLM({"redraft": [redrafted]}), g.id, [g.flag_ids[1]])
    assert ws.store.group(g.id) == new and new.query_covers == [g.flag_ids[1]]
    assert review.can_send(new, new.draft_query, [g.flag_ids[1]])


def test_site_pattern_figures_are_there_after_a_restart(snap, tmp_path):
    from sitesignal.citation import check_citations
    from sitesignal.schemas import Citation
    from tests.test_checks import _visit_pattern
    _visit_pattern(snap, 10, 5)
    del snap.tables["SITESTAT"]
    snap.save(tmp_path / "case" / "data")
    open_ws(tmp_path / "case", tmp_path / "run").run(None)
    again = open_ws(tmp_path / "case", tmp_path / "run")
    cite = [Citation(recid="SITE:701", field="VISITS_OUT_OF_WINDOW", value="45")]
    assert check_citations(again.snap, cite) == []


def test_a_run_opens_after_its_window_check_was_narrowed(snap, tmp_path):
    from tests.test_checks import _visit_pattern
    _visit_pattern(snap, 10, 5)
    del snap.tables["SITESTAT"]
    snap.save(tmp_path / "case" / "data")
    ws = open_ws(tmp_path / "case", tmp_path / "run")
    ws.run(None)
    [check] = [c for c in ws.store.checks() if c.error_type == "R4" and c.status == "approved"]
    windows = [{**w, "visits": [4] if 4 in w["visits"] or "4" in w["visits"] else []} for w in check.logic["windows"]]
    ws.store.save_checks([check.model_copy(update={"logic": {**check.logic, "windows": windows}})])
    again = open_ws(tmp_path / "case", tmp_path / "run")
    rec = again.snap.record("SITE:701")
    assert int(rec["VISITS_OUT_OF_WINDOW"]) <= int(rec["VISITS_CHECKED"]) == 10
