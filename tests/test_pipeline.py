"""The pipeline's failure handling, with scripted LLM responses (no network)."""
import pytest

from sitesignal import pipeline
from sitesignal.checks.registry import builtin_checks, reference_protocol_checks
from sitesignal.citation import check_citations
from sitesignal.llm.client import LLMError, ReplayLLM
from sitesignal.schemas import Citation
from sitesignal.store import Store
from tests.conftest import SUBJECTS, set_value

U = SUBJECTS[0]
CHECKS = builtin_checks() + reference_protocol_checks()
CITE = [{"recid": f"DM:{U}", "field": "AGE", "value": "44"}]
BAD_CITE = [{"recid": f"DM:{U}", "field": "AGE", "value": "45"}]
GOOD = {"answers": [{"flag": "F1", "answer": "ask"}], "explanation": "Age is below the minimum.",
        "citations": CITE, "draft_query": "Please confirm the date of birth for this subject."}
BAD = {**GOOD, "citations": BAD_CITE}
DISMISS = {**GOOD, "answers": [{"flag": "F1", "answer": "dismiss"}], "draft_query": ""}


def critic(**flags):
    """critic(F1="keep") or critic(F1=("drop", citations))"""
    out = []
    for flag, v in flags.items():
        verdict, cites = v if isinstance(v, tuple) else (v, [])
        out.append({"flag": flag, "verdict": verdict, "reason": "Because.", "citations": cites})
    return {"verdicts": out}


def move_visit(snap, subject, visit, date):
    for t, col in (("SV", "SVSTDTC"), ("VS", "VSDTC"), ("LB", "LBDTC")):
        df = snap[t]
        set_value(snap, t, (df.USUBJID == subject) & (df.VISITNUM == visit), col, date)


def judged(*answers, query="Please confirm the Baseline date."):
    """A judge reply that cites whatever Baseline record it was given."""
    def reply(inp):
        rec = inp["records"][0]
        return {"answers": [{"flag": f"F{i}", "answer": a} for i, a in enumerate(answers, 1)], "explanation": "x",
                "citations": [{"recid": rec["RECID"], "field": "SVSTDTC", "value": rec["SVSTDTC"]}],
                "draft_query": query if "ask" in answers else ""}
    return reply


def redrafted(inp):
    rec = inp["records"][0]
    return {"draft_query": "About the remaining visit.",
            "citations": [{"recid": rec["RECID"], "field": "SVSTDTC", "value": rec["SVSTDTC"]}]}


@pytest.fixture
def case(snap, tmp_path):
    set_value(snap, "DM", snap["DM"]["USUBJID"] == U, "AGE", "44")
    return snap, Store(tmp_path / "s.db")


@pytest.fixture
def visits(snap, tmp_path):
    """Subject U is 10 days late at Week 2 and Week 4 (allowed: 3 days)."""
    move_visit(snap, U, "4", "2013-02-02"), move_visit(snap, U, "5", "2013-02-16")
    return snap, Store(tmp_path / "s.db")


def run_all(case, script, **kw):
    snap, store = case
    llm = ReplayLLM(script)
    findings = pipeline.run(snap, CHECKS, store, llm, workers=1, **kw)
    assert {f.candidate.id for f in findings} == {f.candidate.id for f in store.findings()}
    return findings, store.groups(), llm


def run(case, script, **kw):
    [f], [g], llm = run_all(case, script, **kw)
    return f, g, llm


def steps(llm):
    return [c["step"] for c in llm.calls]


def test_citation_check_catches_wrong_value_missing_record_and_invented_id_in_text(snap):
    ok = [Citation(recid=f"DM:{U}", field="AGE", value="70")]
    assert check_citations(snap, ok) == []
    assert check_citations(snap, [Citation(recid=f"DM:{U}", field="AGE", value="71")])
    assert check_citations(snap, [Citation(recid="DM:01-701-9999", field="AGE", value="70")])
    assert check_citations(snap, [Citation(recid=f"DM:{U}", field="WEIGHT", value="70")])
    assert check_citations(snap, ok, ("See AE:01-701-0001:99 for details.",))
    assert check_citations(snap, []) and check_citations(snap, [], require_one=False) == []


def test_happy_path(case):
    f, g, llm = run(case, {"judge": [GOOD], "critic": [critic(F1="keep")]})
    assert (f.explained_by, f.status, f.answer, f.critic_verdict, f.manual_review) == ("llm", "open", "ask", "keep", False)
    assert (g.explained_by, g.draft_query, g.query_covers) == ("llm", GOOD["draft_query"], [f.candidate.id])
    assert f.group_id == g.id and steps(llm) == ["judge", "critic"]


def test_failed_citation_is_retried_once_with_the_problems(case):
    f, _, llm = run(case, {"judge": [BAD, GOOD], "critic": [critic(F1="keep")]})
    assert f.explained_by == "llm" and not f.manual_review
    assert "not '45'" in llm.calls[1]["input"]["previous_attempt_rejected"]["problems"][0]


def test_second_citation_failure_falls_back_to_rule_text_and_is_never_dropped(case):
    f, g, llm = run(case, {"judge": [BAD, BAD], "critic": []})
    assert (f.explained_by, f.manual_review, f.status, f.answer) == ("rule", True, "open", None)
    assert (g.explained_by, g.manual_review, g.explanation) == ("rule", True, f.candidate.summary) and g.citation_errors
    assert steps(llm) == ["judge", "judge"]      # no third try, no critic


def test_bad_answer_set_is_retried_once_then_falls_back(visits):
    fs, [g], llm = run_all(visits, {"judge": [judged("ask"), judged("ask")]})
    assert steps(llm) == ["judge", "judge"] and g.manual_review
    assert "F2" in llm.calls[1]["input"]["previous_attempt_rejected"]["problems"][0]
    assert [(f.status, f.answer) for f in fs] == [("open", None)] * 2


def test_llm_error_twice_falls_back(case):
    f, _, _ = run(case, {"judge": [LLMError("refusal"), LLMError("timeout")], "critic": []})
    assert f.explained_by == "rule" and f.manual_review


def test_dismissed_flag_is_kept_visible_and_skips_the_critic(case):
    f, g, llm = run(case, {"judge": [DISMISS]})
    assert f.status == "not_issue" and steps(llm) == ["judge"] and (g.draft_query, g.query_covers) == ("", [])


def test_visit_group_gets_one_judge_call_for_all_its_flags(visits):
    fs, [g], llm = run_all(visits, {"judge": [judged("ask", "ask")], "critic": [critic(F1="keep", F2="keep")]})
    assert steps(llm) == ["judge", "critic"] and len(fs) == 2
    assert sorted(g.query_covers) == sorted(f.candidate.id for f in fs)


def test_no_critic_call_when_nothing_is_asked(visits):
    fs, [g], llm = run_all(visits, {"judge": [judged("record", "record")]})
    assert steps(llm) == ["judge"] and g.draft_query == ""
    assert [(f.status, f.answer) for f in fs] == [("open", "record")] * 2


def test_a_query_written_when_nothing_is_asked_is_removed(visits):
    reply = lambda inp: {**judged("record", "record")(inp), "draft_query": "Please explain."}
    _, [g], _ = run_all(visits, {"judge": [reply]})
    assert (g.draft_query, g.query_covers) == ("", [])


def baseline_cite(snap):
    rec = snap["SV"].query("USUBJID == @U and VISITNUM == '3'").iloc[0]
    return [{"recid": rec.RECID, "field": "SVSTDTC", "value": rec.SVSTDTC}]


def test_critic_drops_one_of_two_flags_and_the_query_is_redrafted(visits):
    drop = critic(F1=("drop", baseline_cite(visits[0])), F2="keep")
    _, [g], llm = run_all(visits, {"judge": [judged("ask", "ask")], "critic": [drop], "redraft": [redrafted]})
    assert steps(llm) == ["judge", "critic", "redraft"]
    kept = g.flag_ids[1]
    assert (g.query_covers, g.draft_query) == ([kept], "About the remaining visit.")
    assert [visits[1].finding(i).status for i in g.flag_ids] == ["dropped_by_critic", "open"]


def test_failed_redraft_uses_a_rule_written_query_for_the_kept_flag(visits):
    drop = critic(F1=("drop", baseline_cite(visits[0])), F2="keep")
    _, [g], _ = run_all(visits, {"judge": [judged("ask", "ask")], "critic": [drop],
                                 "redraft": [LLMError("a"), LLMError("b")]})
    kept, dropped = visits[1].finding(g.flag_ids[1]).candidate, visits[1].finding(g.flag_ids[0]).candidate
    assert g.manual_review and g.query_covers == [kept.id]
    assert kept.summary in g.draft_query and dropped.summary not in g.draft_query


def test_all_ask_flags_dropped_leaves_no_query(case):
    f, g, llm = run(case, {"judge": [GOOD], "critic": [critic(F1=("drop", CITE))]})
    assert f.status == "dropped_by_critic" and case[1].finding(f.candidate.id) is not None
    assert (g.draft_query, g.query_covers) == ("", []) and steps(llm) == ["judge", "critic"]


@pytest.mark.parametrize("cites", [BAD_CITE, []])
def test_critic_drop_with_bad_or_missing_citation_keeps_the_finding(case, cites):
    f, _, llm = run(case, {"judge": [GOOD], "critic": [critic(F1=("drop", cites))]})
    assert (f.status, f.critic_verdict) == ("open", "rejected")
    assert steps(llm) == ["judge", "critic"]     # critic is not retried


def test_missing_or_repeated_critic_verdict_means_keep(visits):
    drop = ("drop", baseline_cite(visits[0]))
    twice = {"verdicts": critic(F1=drop)["verdicts"] * 2}
    fs, [g], _ = run_all(visits, {"judge": [judged("ask", "ask")], "critic": [twice]})
    assert all(f.status == "open" for f in fs) and len(g.query_covers) == 2


def test_critic_error_twice_keeps_the_finding(case):
    f, _, _ = run(case, {"judge": [GOOD], "critic": [LLMError("a"), LLMError("b")]})
    assert f.status == "open" and f.critic_verdict == "not_run"


def test_critic_downgrade_lowers_priority(case):
    f, g, _ = run(case, {"judge": [GOOD], "critic": [critic(F1="downgrade")]})
    assert f.status == "open" and f.critic_verdict == "downgrade" and f.candidate.priority == g.priority == 1.5


def test_rejected_finding_is_not_raised_again_and_costs_no_llm_call(case):
    f, _, _ = run(case, {"judge": [GOOD], "critic": [critic(F1="keep")]})
    case[1].decide(f.candidate.id, "rejected", "K. Yu", reason="Confirmed with site")
    [f2], groups, llm = run_all(case, {})
    assert f2.status == "suppressed" and llm.calls == [] and groups == []


def test_decided_flag_of_the_same_patient_is_shown_as_context(visits):
    [a, b], _, _ = run_all(visits, {"judge": [judged("record", "record")]})
    visits[1].decide(a.candidate.id, "recorded", "K. Yu")
    fs, [g], llm = run_all(visits, {"judge": [judged("record")]})
    assert g.flag_ids == [b.candidate.id] and {f.status for f in fs} == {"recorded", "open"}
    [earlier] = llm.calls[0]["input"]["earlier_decisions"]
    assert earlier["decision"] == "recorded" and earlier["summary"] == a.candidate.summary


def test_without_llm_findings_carry_rule_text(case):
    snap, store = case
    f = pipeline.run(snap, CHECKS, store, None)[0]
    assert f.explained_by == "rule" and not f.manual_review and f.critic_verdict == "not_run"
    assert store.groups()[0].draft_query


def test_undecided_group_is_not_paid_for_twice(case):
    run(case, {"judge": [GOOD], "critic": [critic(F1="downgrade")]})
    f, g, llm = run(case, {})
    assert llm.calls == [] and (f.answer, f.critic_verdict, g.draft_query) == ("ask", "downgrade", GOOD["draft_query"])


def test_saved_result_does_not_undo_a_separation(visits):
    snap, store = visits
    fs, _, _ = run_all(visits, {"judge": [judged("record", "record")]})
    store.separate([f.candidate.id for f in fs], "K. Yu")
    fs, [g], llm = run_all(visits, {})
    assert llm.calls == [] and g.kind == "separated" and {f.group_id for f in fs} == {g.id}


def test_changed_record_is_judged_again(case):
    run(case, {"judge": [GOOD], "critic": [critic(F1="keep")]})
    set_value(case[0], "DM", case[0]["DM"]["USUBJID"] == U, "SEX", "M")
    _, _, llm = run(case, {"judge": [GOOD], "critic": [critic(F1="keep")]})
    assert steps(llm) == ["judge", "critic"]


def test_failed_group_is_tried_again_on_the_next_run(case):
    run(case, {"judge": [GOOD], "critic": [LLMError("a"), LLMError("b")]})
    f, _, llm = run(case, {"judge": [GOOD], "critic": [critic(F1="keep")]})
    assert steps(llm) == ["judge", "critic"] and f.critic_verdict == "keep"


def dismiss_age(inp):
    return {**DISMISS, "citations": [{"recid": inp["records"][0]["RECID"], "field": "AGE", "value": "44"}]}


@pytest.fixture
def three(snap, tmp_path):
    for u in SUBJECTS:
        set_value(snap, "DM", snap["DM"]["USUBJID"] == u, "AGE", "44")
    return snap, Store(tmp_path / "s.db")


def test_interrupted_run_keeps_paid_results(three):
    with pytest.raises(KeyboardInterrupt):
        pipeline.run(three[0], CHECKS, three[1], ReplayLLM({"judge": [dismiss_age, KeyboardInterrupt()]}), workers=1)
    fs, _, llm = run_all(three, {"judge": [dismiss_age, dismiss_age]})
    assert len(llm.calls) == 2 and [f.status for f in fs] == ["not_issue"] * 3


def test_every_call_failing_still_stores_every_flag_for_manual_review(three):
    fs, groups, _ = run_all(three, {"judge": [LLMError("401")] * 6})
    assert len(fs) == 3 and all(f.manual_review and f.status == "open" and f.answer is None for f in fs)
    assert all(g.manual_review for g in groups)


def test_overall_limit_marks_the_rest_not_reviewed(three):
    fs, groups, llm = run_all(three, {"judge": [dismiss_age]}, max_llm_groups=1)
    assert len(llm.calls) == 1 and sorted(g.not_reviewed for g in groups) == [False, True, True]
    assert sorted(f.explained_by for f in fs) == ["llm", "rule", "rule"]
    _, groups, llm = run_all(three, {"judge": [dismiss_age]}, max_llm_groups=1)      # a saved result is free
    assert len(llm.calls) == 1 and sum(g.not_reviewed for g in groups) == 1


def test_small_deviations_are_never_sent_to_the_llm(snap, tmp_path):
    move_visit(snap, U, "4", "2013-01-27")           # 4 days late, window 3
    fs, [g], llm = run_all((snap, Store(tmp_path / "s.db")), {})
    assert (g.kind, llm.calls, len(fs)) == ("small_deviations", [], 1) and not g.not_reviewed


def test_same_visit_flagged_by_two_window_checks_is_one_flag(visits):
    ref = next(c for c in CHECKS if c.id == "REF-R4")
    twin = ref.model_copy(update={"id": "P9", "logic": {**ref.logic, "windows": [{"visits": [4], "days": 5}]}})
    snap, store = visits
    fs = pipeline.run(snap, CHECKS + [twin], store, None)
    assert len(fs) == 2 and len(store.groups()[0].flag_ids) == 2


def test_critic_sees_the_subject_and_the_judge_only_the_flag(case):
    _, _, llm = run(case, {"judge": [GOOD], "critic": [critic(F1="keep")]})
    assert [r["RECID"] for r in llm.calls[0]["input"]["records"]] == [f"DM:{U}"]
    others = {r["RECID"] for r in llm.calls[1]["input"]["other_records"]}
    assert f"AE:{U}:1" in others and f"CM:{U}:1" in others and not any(SUBJECTS[1] in r for r in others)


def test_llm_log_is_stored(case):
    _, store = case
    store.log_llm_call({"step": "judge", "prompt_version": "judge_v2", "model": "m", "ref": "G-1",
                        "input": "{}", "output": "{}", "input_tokens": 10, "output_tokens": 5, "seconds": 1.0})
    assert store.usage()["calls"] == 1 and store.llm_calls("G-1")[0]["step"] == "judge"


# ---------------------------------------------------------------- step 1: proposed checks
PROTOCOL = "3.1 Visits 4 and 5 should occur within 3 days of their\nscheduled date. [1] Males and females at least 50 years of age."


def _proposal(**kw):
    base = dict(title="t", rule="r", protocol_section="3.1", protocol_quote="at least 50 years of age",
                logic_type="value_range", table="DM", field="AGE", min=50, max=None, anchor_visit=None,
                windows=None, terms=None, lookback_days=None, open_questions=[])
    return {**base, **kw}


def test_proposed_checks_are_stored_unapproved_and_do_not_run(case):
    from sitesignal.llm import propose_checks as step1
    snap, store = case
    llm = ReplayLLM({"propose_checks": [{"checks": [
        _proposal(),
        _proposal(protocol_quote="Visits 4 and 5 should occur within 3 days of their scheduled date",
                  logic_type="visit_window", anchor_visit=3, windows=[{"visits": [4, 5], "days": 3}]),
        _proposal(protocol_quote="Subjects must be under 40."),            # invented quote
        _proposal(logic_type="not_executable"),
        _proposal(min=None),                                               # logic that cannot run
    ]}]})
    checks = step1.propose_checks(llm, PROTOCOL)
    assert [c.error_type for c in checks[:2]] == ["R5", "R4"]
    assert [c.quote_verified for c in checks] == [True, True, False, True, True]
    assert [step1.can_approve(c) for c in checks] == [True, True, True, False, False]
    assert all(c.status == "proposed" and c.source == "llm" for c in checks)
    store.save_checks(builtin_checks() + checks)
    assert not [f for f in pipeline.run(snap, store.checks(), store, None) if f.candidate.error_type == "R5"]
    store.decide_check(checks[0], "approved", "K. Yu")
    assert [f for f in pipeline.run(snap, store.checks(), store, None) if f.candidate.error_type == "R5"]


def test_a_dismissed_late_visit_is_recorded_not_dismissed(visits):
    from sitesignal import review
    fs, [g], llm = run_all(visits, {"judge": [judged("dismiss", "dismiss")]})
    assert [(f.status, f.answer) for f in fs] == [("open", "record")] * 2 and steps(llm) == ["judge"]
    assert review.bulk_line(g, fs) == "nothing_to_ask"


def test_a_saved_dismissal_of_a_late_visit_is_read_as_record(visits):
    _, store = visits
    run_all(visits, {"judge": [judged("record", "record")]})
    old = store.db.execute("SELECT body FROM results").fetchone()[0]     # as saved before this rule
    store.db.execute("UPDATE results SET body = ?", (old.replace('"answer": "record"', '"answer": "dismiss"').replace('"status": "open"', '"status": "not_issue"'),))
    store.db.commit()
    assert '"answer": "dismiss"' in store.db.execute("SELECT body FROM results").fetchone()[0]
    fs, _, llm = run_all(visits, {})
    assert llm.calls == [] and [(f.status, f.answer) for f in fs] == [("open", "record")] * 2
