import json

from eval.score import score
from sitesignal.llm.client import ReplayLLM
from tests.test_pipeline import U, judged, move_visit
from tests.test_workspace import open_ws


def build(snap, tmp_path):
    snap.save(tmp_path / "case" / "clean")
    move_visit(snap, U, "4", "2013-02-02")
    snap.save(tmp_path / "case" / "data")
    recid = snap["SV"].query("USUBJID == @U and VISITNUM == '4'").RECID.iloc[0]
    entry = dict(id="E1", type="R4", level="record", negative=False, usubjid=U, siteid="701", recids=[recid], detail="")
    (tmp_path / "case" / "injection_log.json").write_text(json.dumps({"entries": [entry]}))
    return tmp_path / "case"


def test_recorded_planted_visit_counts_as_found_and_is_reported_separately(snap, tmp_path):
    case = build(snap, tmp_path)
    ws = open_ws(case, tmp_path / "run")
    ws.run(ReplayLLM({"judge": [judged("record")]}), workers=1)
    s = score(case, tmp_path / "run")["summary"]
    assert (s["found"], s["false_alarms"], s["planted_visit_errors_recorded"]) == (1, 0, 1)
    assert (s["groups_total"], s["groups_to_open"], s["queries_drafted"], s["fallback_rate"]) == (1, 0, 0, 0)


def test_a_dismissed_planted_visit_counts_as_recorded_in_bulk(snap, tmp_path):
    case = build(snap, tmp_path)
    ws = open_ws(case, tmp_path / "run")
    ws.run(ReplayLLM({"judge": [judged("dismiss")]}), workers=1)
    s = score(case, tmp_path / "run")["summary"]
    assert (s["found"], s["flags_dismissed"], s["planted_visit_errors_recorded"], s["groups_to_open"]) == (1, 0, 1, 0)


def test_site_pattern_is_not_scored(snap, tmp_path):
    from sitesignal.pipeline import rule_finding
    from sitesignal.schemas import Candidate
    case = build(snap, tmp_path)
    ws = open_ws(case, tmp_path / "run")
    ws.run(None)
    ws.store.save_finding(rule_finding(Candidate(id="S6-1", check_id="SITE-S6", error_type="S6", level="site",
                                                 siteid="701", recids=["SITE:701"], summary="x")))
    r = score(case, tmp_path / "run")
    assert r["summary"]["false_alarms"] == 0 and "S6" not in {x["type"] for x in r["per_type"]}
    assert r["summary"]["queries_drafted"] == 1


def test_a_planted_visit_the_critic_dropped_is_missed_and_counted_as_recorded_in_bulk(snap, tmp_path):
    from tests.test_pipeline import critic
    case = build(snap, tmp_path)
    ws = open_ws(case, tmp_path / "run")
    rec = ws.snap.record(f"SV:{U}:3")
    cite = [{"recid": rec["RECID"], "field": "SVSTDTC", "value": rec["SVSTDTC"]}]
    ws.run(ReplayLLM({"judge": [judged("ask")], "critic": [critic(F1=("drop", cite))]}), workers=1)
    s = score(case, tmp_path / "run")["summary"]
    assert (s["found"], s["planted_visit_errors_recorded"], s["groups_to_open"]) == (0, 1, 0)
