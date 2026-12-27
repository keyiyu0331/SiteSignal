"""What the LLM is sent for a group, and how its answers are checked."""
import json

import pytest

from sitesignal.checks.registry import builtin_checks, reference_protocol_checks, run_checks
from sitesignal.grouping import build_groups
from sitesignal.llm import critic, judge
from sitesignal.llm.client import ReplayLLM, load_prompt
from sitesignal.schemas import GroupJudgment
from tests.conftest import SUBJECTS, set_value

U = SUBJECTS[0]
CHECKS = {c.id: c for c in builtin_checks() + reference_protocol_checks()}


@pytest.fixture
def visits(snap):
    """Subject U is 10 days late at Week 2 and Week 4 (window 3 days)."""
    for visit, date in (("4", "2013-02-02"), ("5", "2013-02-16")):
        for t, col in (("SV", "SVSTDTC"), ("VS", "VSDTC"), ("LB", "LBDTC")):
            df = snap[t]
            set_value(snap, t, (df.USUBJID == U) & (df.VISITNUM == visit), col, date)
    cands = {c.id: c for c in run_checks(snap, list(CHECKS.values())) if c.error_type == "R4"}
    [group] = build_groups(list(cands.values()), set(), set())
    assert len(group.flag_ids) == 2
    return snap, group, cands


def answer(group, answers, query="Please confirm the Baseline date."):
    return GroupJudgment(answers=[{"flag": f, "answer": a} for f, a in answers], explanation="x", citations=[],
                         draft_query=query)


def test_input_has_labels_facts_and_no_repeated_records(visits):
    snap, group, cands = visits
    p = json.loads(judge.build_group_input(snap, group, cands, CHECKS, [{"summary": "s", "decision": "accepted"}]))
    assert [f["flag"] for f in p["flags"]] == ["F1", "F2"]
    assert all(f["facts"]["days_from_planned"] == 10 and f["rule"] and f["record_ids"] for f in p["flags"])
    ids = [r["RECID"] for r in p["records"] + p["context_records"]]
    baseline = snap["SV"].query("USUBJID == @U and VISITNUM == '3'").RECID.iloc[0]
    assert len(ids) == len(set(ids)) == 3 and baseline in ids
    assert (p["subject"], p["site"], p["earlier_decisions"][0]["decision"]) == (U, "701", "accepted")


def test_answer_problems(visits):
    _, group, _ = visits
    assert judge.answer_problems(group, answer(group, [("F1", "ask"), ("F2", "record")])) == []
    assert judge.answer_problems(group, answer(group, [("F1", "record"), ("F2", "dismiss")], "")) == []
    for bad, text in ((answer(group, [("F1", "ask")]), "F2"),
                      (answer(group, [("F1", "ask"), ("F1", "ask"), ("F2", "ask")]), "F1"),
                      (answer(group, [("F1", "ask"), ("F2", "ask"), ("F9", "ask")]), "F9"),
                      (answer(group, [("F1", "ask"), ("F2", "ask")], " "), "query")):
        [problem] = judge.answer_problems(group, bad)
        assert text in problem
    lab = group.model_copy(update={"error_type": "R7"})
    [problem] = judge.answer_problems(lab, answer(group, [("F1", "ask"), ("F2", "record")]))
    assert "record" in problem and "F2" in problem


def test_critic_input_has_only_ask_flags_and_no_other_patient(visits):
    snap, group, cands = visits
    text = critic.build_group_input(snap, group, cands, [group.flag_ids[1]])
    p = json.loads(text)
    assert [f["flag"] for f in p["flags"]] == ["F2"]
    assert not any(other in text for other in SUBJECTS[1:])
    assert f"AE:{U}:1" in {r["RECID"] for r in p["other_records"]}


def test_redraft_input_lists_only_the_given_flags(visits):
    snap, group, cands = visits
    llm = ReplayLLM({"redraft": [{"draft_query": "q", "citations": []}]})
    assert judge.redraft(llm, snap, group, cands, CHECKS, [group.flag_ids[1]]).draft_query == "q"
    call = llm.calls[0]
    assert [f["flag"] for f in call["input"]["flags"]] == ["F2"] and call["ref"] == group.id
    other = cands[group.flag_ids[0]].recids[0]
    assert other not in json.dumps(call["input"])


def test_judge_v2_contains_the_visit_rule():
    rule = ('For a visit date outside its window, answer "ask" only when something suggests an error in the data: '
            "the date looks mistyped, the visit is far from the patient's usual pattern, or all visits are shifted "
            "by a similar amount. An ordinary late or early visit, such as one visit 6 days late with nothing else "
            'unusual, is "record": it is a real deviation, and there is nothing to ask.')
    assert rule in " ".join(load_prompt("judge_v2").split())
