"""The pipeline's failure handling, with scripted LLM responses (no network)."""
import pytest

from sitesignal import pipeline
from sitesignal.checks.registry import builtin_checks, reference_protocol_checks
from sitesignal.citation import check_citations
from sitesignal.llm.client import LLMError, ReplayLLM
from sitesignal.schemas import Citation
from sitesignal.store import Store
from tests.conftest import SUBJECTS, add_row, set_value

U = SUBJECTS[0]
CHECKS = builtin_checks() + reference_protocol_checks()
GOOD = {"classification": "issue", "explanation": "Age is below the minimum.",
        "citations": [{"recid": f"DM:{U}", "field": "AGE", "value": "44"}],
        "draft_query": "Please confirm the date of birth for this subject."}
BAD = {**GOOD, "citations": [{"recid": f"DM:{U}", "field": "AGE", "value": "45"}]}
KEEP = {"verdict": "keep", "reason": "Nothing refutes it.", "citations": []}


@pytest.fixture
def case(snap, tmp_path):
    set_value(snap, "DM", snap["DM"]["USUBJID"] == U, "AGE", "44")
    return snap, Store(tmp_path / "s.db")


def run(case, script, **kw):
    snap, store = case
    llm = ReplayLLM(script)
    findings = pipeline.run(snap, CHECKS, store, llm, workers=1, **kw)
    assert len(findings) == 1
    return findings[0], llm


def test_citation_check_catches_wrong_value_missing_record_and_invented_id_in_text(snap):
    ok = [Citation(recid=f"DM:{U}", field="AGE", value="70")]
    assert check_citations(snap, ok) == []
    assert check_citations(snap, [Citation(recid=f"DM:{U}", field="AGE", value="71")])
    assert check_citations(snap, [Citation(recid="DM:01-701-9999", field="AGE", value="70")])
    assert check_citations(snap, [Citation(recid=f"DM:{U}", field="WEIGHT", value="70")])
    assert check_citations(snap, ok, ("See AE:01-701-0001:99 for details.",))
    assert check_citations(snap, []) and check_citations(snap, [], require_one=False) == []


def test_happy_path(case):
    f, llm = run(case, {"judge": [GOOD], "critic": [KEEP]})
    assert (f.explained_by, f.status, f.critic_verdict, f.manual_review) == ("llm", "open", "keep", False)
    assert [c["step"] for c in llm.calls] == ["judge", "critic"]


def test_failed_citation_is_retried_once_with_the_problems(case):
    f, llm = run(case, {"judge": [BAD, GOOD], "critic": [KEEP]})
    assert f.explained_by == "llm" and not f.manual_review
    assert "previous_attempt_rejected" in llm.calls[1]["input"]
    assert "not '45'" in llm.calls[1]["input"]["previous_attempt_rejected"]["problems"][0]


def test_second_citation_failure_falls_back_to_rule_text_and_is_never_dropped(case):
    f, llm = run(case, {"judge": [BAD, BAD], "critic": []})
    assert (f.explained_by, f.manual_review, f.status) == ("rule", True, "open")
    assert f.explanation == f.candidate.summary and f.citation_errors
    assert [c["step"] for c in llm.calls] == ["judge", "judge"]      # no third try, no critic


def test_llm_error_twice_falls_back(case):
    f, _ = run(case, {"judge": [LLMError("refusal"), LLMError("timeout")], "critic": []})
    assert f.explained_by == "rule" and f.manual_review


def test_not_issue_is_kept_visible_and_skips_the_critic(case):
    f, llm = run(case, {"judge": [{**GOOD, "classification": "not_issue", "draft_query": ""}], "critic": []})
    assert f.status == "not_issue" and len(llm.calls) == 1


def test_critic_drop_with_valid_citation_drops_but_keeps_the_finding_stored(case):
    drop = {"verdict": "drop", "reason": "Refuted.", "citations": GOOD["citations"]}
    f, _ = run(case, {"judge": [GOOD], "critic": [drop]})
    assert f.status == "dropped_by_critic" and case[1].finding(f.candidate.id) is not None


def test_critic_drop_with_bad_or_missing_citation_keeps_the_finding(case):
    for cites in (BAD["citations"], []):
        f, llm = run(case, {"judge": [GOOD], "critic": [{"verdict": "drop", "reason": "x", "citations": cites}]})
        assert (f.status, f.critic_verdict) == ("open", "rejected")
        assert [c["step"] for c in llm.calls] == ["judge", "critic"]     # critic is not retried


def test_critic_error_twice_keeps_the_finding(case):
    f, _ = run(case, {"judge": [GOOD], "critic": [LLMError("a"), LLMError("b")]})
    assert f.status == "open" and f.critic_verdict == "not_run"


def test_critic_downgrade_lowers_priority(case):
    f, _ = run(case, {"judge": [GOOD], "critic": [{"verdict": "downgrade", "reason": "Minor.", "citations": []}]})
    assert f.status == "open" and f.critic_verdict == "downgrade" and f.candidate.priority == 1.5


def test_rejected_finding_is_not_raised_again_and_costs_no_llm_call(case):
    f, _ = run(case, {"judge": [GOOD], "critic": [KEEP]})
    case[1].decide(f.candidate.id, "rejected", "K. Yu", reason="Confirmed with site")
    f2, llm = run(case, {"judge": [], "critic": []})
    assert f2.status == "suppressed" and llm.calls == []


def test_without_llm_findings_carry_rule_text(case):
    snap, store = case
    f = pipeline.run(snap, CHECKS, store, None)[0]
    assert f.explained_by == "rule" and not f.manual_review and f.critic_verdict == "not_run"


def test_llm_cap_per_type(snap, tmp_path):
    for u in SUBJECTS:
        set_value(snap, "DM", snap["DM"]["USUBJID"] == u, "AGE", "44")
    good = lambda inp: {**GOOD, "citations": [{"recid": inp["records"][0]["RECID"], "field": "AGE", "value": "44"}]}
    llm = ReplayLLM({"judge": [good], "critic": [KEEP]})
    fs = pipeline.run(snap, CHECKS, Store(tmp_path / "s.db"), llm, max_llm_per_type=1, workers=1)
    assert sorted(f.explained_by for f in fs) == ["llm", "rule", "rule"]


def test_judge_sees_only_the_candidate_records_and_critic_sees_the_subject(case):
    case[0].tables["AE"].loc[0, "AEENDTC"] = ""
    f, llm = run(case, {"judge": [GOOD], "critic": [KEEP]})
    assert [r["RECID"] for r in llm.calls[0]["input"]["records"]] == [f"DM:{U}"]
    others = {r["RECID"] for r in llm.calls[1]["input"]["other_records"]}
    assert f"AE:{U}:1" in others and f"CM:{U}:1" in others and not any(SUBJECTS[1] in r for r in others)


def test_decisions_and_llm_log_are_stored(case):
    snap, store = case
    f, _ = run(case, {"judge": [GOOD], "critic": [KEEP]})
    store.decide(f.candidate.id, "accepted", "K. Yu", query_text="Edited query.")
    saved = store.finding(f.candidate.id)
    assert saved.status == "accepted" and saved.draft_query == "Edited query."
    store.log_llm_call({"step": "judge", "prompt_version": "judge_v1", "model": "m", "ref": f.candidate.id,
                        "input": "{}", "output": "{}", "input_tokens": 10, "output_tokens": 5, "seconds": 1.0})
    assert store.usage()["calls"] == 1 and store.llm_calls(f.candidate.id)[0]["step"] == "judge"
