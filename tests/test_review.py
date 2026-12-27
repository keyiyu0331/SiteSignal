"""Reviewer actions: what may be closed in bulk, what a query covers, what is exported."""
import pytest

from sitesignal import pipeline, review
from sitesignal.grouping import make_group
from sitesignal.llm.client import ReplayLLM
from sitesignal.schemas import Finding
from sitesignal.store import Store

from tests.test_grouping import flag, r4
from tests.test_pipeline import CHECKS, U, judged, move_visit


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "s.db")


def put(store, kind, cands, answers=None, llm=True, **kw):
    """Store a group; `answers` line up with `cands`."""
    g = make_group(kind, cands)
    answers = dict(zip([c.id for c in cands], answers or [None] * len(cands)))
    ask = [i for i in g.flag_ids if answers[i] == "ask"]
    if llm:
        g = g.model_copy(update={"explained_by": "llm", "explanation": "LLM reason.", "query_covers": ask,
                                 "draft_query": "Please confirm." if ask else ""})
    g = g.model_copy(update=kw)
    store.save_group(g)
    for c in cands:
        store.save_finding(Finding(candidate=c, group_id=g.id, answer=answers[c.id],
                                   explained_by="llm" if llm else "rule",
                                   status="not_issue" if answers[c.id] == "dismiss" else "open"))
    return g


def line(store, g):
    return review.bulk_line(g, [store.finding(i) for i in g.flag_ids])


def test_bulk_lines(store):
    assert line(store, put(store, "small_deviations", [r4("A", 1, 4)], llm=False)) == "small"
    assert line(store, put(store, "patient", [r4("B", 5, 9), r4("B", 6, 10)], ["record", "record"])) == "nothing_to_ask"


@pytest.mark.parametrize("kind, answers, kw", [
    ("patient", ["record", "ask"], {}), ("patient", ["record", "dismiss"], {}),
    ("odd_one_out", ["record", "record"], {}), ("separated", ["record", "record"], {}),
    ("patient", ["record", "record"], {"manual_review": True}), ("patient", None, {"llm": False}),
])
def test_nothing_to_ask_excludes_ask_dismiss_odd_manual_review_separated_and_rule_text(store, kind, answers, kw):
    assert line(store, put(store, kind, [r4("A", 5, 9), r4("A", 6, 10)], answers, **kw)) is None


@pytest.mark.parametrize("etype", ["R1", "R2", "R3", "R5", "R6", "R7", "P1"])
def test_safety_types_never_reach_a_bulk_line(store, etype):
    assert line(store, put(store, "patient", [flag(etype, "A")], ["record"])) is None


def test_a_decided_ask_still_keeps_the_group_out_of_the_line(store):
    a, b = r4("A", 9, 13), r4("A", 5, 9)
    g = put(store, "patient", [a, b], ["ask", "record"])
    review.send_query(store, g.id, [a.id], "Please confirm.", "K. Yu")
    assert line(store, store.group(g.id)) is None


def test_record_line_skips_flags_decided_since_the_page_was_drawn(store):
    a, b, c = r4("A", 1, 4), r4("B", 1, 4), r4("C", 5, 9)
    g = put(store, "small_deviations", [a, b], llm=False)
    put(store, "patient", [c], ["ask"])
    review.close(store, g.id, [a.id], "typing error fixed", "K. Yu")
    assert review.record_line(store, "small", "K. Yu") == 1
    assert [store.finding(x.id).status for x in (a, b, c)] == ["rejected", "recorded", "open"]
    assert store.decisions()[-1]["method"] == "bulk: small deviations"
    assert review.record_line(store, "small", "K. Yu") == 0


def test_record_line_for_groups_the_llm_read(store):
    put(store, "patient", [r4("A", 5, 9), r4("A", 6, 10)], ["record", "record"])
    small = put(store, "small_deviations", [r4("B", 1, 4)], llm=False)
    assert review.record_line(store, "nothing_to_ask", "K. Yu") == 2
    assert store.decisions()[-1]["method"] == "bulk: nothing to ask"
    assert store.finding(small.flag_ids[0]).status == "open"


def test_unticking_blocks_sending_until_the_text_changes(store):
    a, b = r4("A", 9, 13), r4("A", 5, 9)
    g = put(store, "patient", [a, b], ["ask", "ask"])
    assert review.can_send(g, "Please confirm.", [b.id, a.id])
    assert not review.can_send(g, "Please confirm. ", [a.id])
    assert review.can_send(g, "About one visit only.", [a.id])
    assert not review.can_send(g, "About one visit only.", []) and not review.can_send(g, "  ", [a.id, b.id])
    with pytest.raises(ValueError):
        review.send_query(store, g.id, [a.id], "Please confirm.", "K. Yu")
    assert store.decisions() == []


def test_one_query_id_and_every_record_listed(store):
    a, b = r4("A", 9, 13), r4("A", 5, 9)
    g = put(store, "patient", [a, b], ["ask", "ask"])
    qid = review.send_query(store, g.id, [a.id, b.id], "Please confirm.", "K. Yu")
    [row] = review.query_rows(store)
    assert row["query_id"] == qid and qid.startswith("Q-") and row["query_text"] == "Please confirm."
    assert set(row["records"].split("; ")) == {*a.recids, *b.recids}
    assert (row["subject"], row["site"], row["approved_by"]) == ("A", "701", "K. Yu")


def test_query_cannot_cover_the_study_wide_group(store):
    a, b = r4("A", 1, 4), r4("B", 1, 4)
    g = put(store, "small_deviations", [a, b], llm=False)
    with pytest.raises(ValueError):
        review.send_query(store, g.id, [a.id, b.id], "Please confirm.", "K. Yu")


def test_close_needs_a_reason_and_record_refuses_non_visit_flags(store):
    lab = flag("R7", "A")
    g = put(store, "patient", [lab], ["ask"])
    with pytest.raises(ValueError):
        review.close(store, g.id, [lab.id], "  ", "K. Yu")
    with pytest.raises(ValueError):
        review.record(store, g.id, [lab.id], "K. Yu")
    assert store.decisions() == []


def test_actions_refuse_flags_of_another_group_or_already_decided(store):
    a, b = r4("A", 9, 13), r4("B", 9, 13)
    g = put(store, "patient", [a], ["record"])
    put(store, "patient", [b], ["record"])
    for ids in ([b.id], []):
        with pytest.raises(ValueError):
            review.record(store, g.id, ids, "K. Yu")
    review.record(store, g.id, [a.id], "K. Yu")
    with pytest.raises(ValueError):
        review.record(store, g.id, [a.id], "K. Yu")
    assert len(store.decisions()) == 1


def test_separated_flags_get_one_group_per_patient_that_can_be_queried(store):
    a1, a2, b, c = r4("A", 1, 4), r4("A", 2, 5), r4("B", 1, 4), r4("C", 1, 4)
    g = put(store, "small_deviations", [a1, a2, b, c], llm=False)
    new = review.separate(store, [a1.id, b.id], "K. Yu")
    assert sorted((x.usubjid, x.kind) for x in new) == [("A", "separated"), ("B", "separated")]
    [a_group] = [x for x in review.separate(store, [a2.id], "K. Yu")]          # joins A's existing group
    assert set(a_group.flag_ids) == {a1.id, a2.id} and len(store.groups()) == 3
    assert store.group(g.id).flag_ids == [c.id]
    review.send_query(store, a_group.id, a_group.flag_ids, a_group.draft_query, "K. Yu")
    assert store.finding(a1.id).status == "accepted" and store.separated() == {a1.id, a2.id, b.id}


def test_separating_a_group_the_llm_read_keeps_its_reason_and_removes_the_empty_group(store):
    a, b = r4("A", 5, 9), r4("A", 6, 10)
    g = put(store, "patient", [a, b], ["record", "record"])
    [new] = review.separate(store, [a.id, b.id], "K. Yu")
    assert store.groups() == [new] and store.group(g.id) is None
    assert (new.explanation, new.explained_by) == ("LLM reason.", "llm") and a.summary in new.draft_query
    assert line(store, new) is None


def test_separated_flag_stays_separate_after_a_rerun(snap, store):
    move_visit(snap, U, "4", "2013-02-02")
    pipeline.run(snap, CHECKS, store, ReplayLLM({"judge": [judged("record")]}), workers=1)
    [g] = store.groups()
    assert line(store, g) == "nothing_to_ask"
    review.separate(store, g.flag_ids, "K. Yu")
    pipeline.run(snap, CHECKS, store, ReplayLLM({"judge": [judged("record")]}), workers=1)
    [g] = store.groups()
    assert g.kind == "separated" and line(store, g) is None


def test_reopen_after_the_group_is_gone(snap, store):
    move_visit(snap, U, "4", "2013-02-02")
    [f] = pipeline.run(snap, CHECKS, store, None)
    review.record(store, f.group_id, [f.candidate.id], "K. Yu")
    pipeline.run(snap, CHECKS, store, None)
    assert store.groups() == []
    review.reopen(store, f.candidate.id, "K. Yu")
    [g] = store.groups()
    assert store.finding(f.candidate.id).group_id == g.id and store.finding(f.candidate.id).status == "open"
    review.send_query(store, g.id, g.flag_ids, g.draft_query, "K. Yu")
    with pytest.raises(ValueError):
        review.reopen(store, "R4-unknown", "K. Yu")


def test_progress_does_not_count_llm_dismissals(store):
    a, b, c = r4("A", 9, 13), r4("A", 8, 12), r4("A", 5, 9)
    g = put(store, "patient", [a, b, c], ["dismiss", "record", "ask"])
    assert review.progress(store) == (0, 3)
    review.close(store, g.id, [a.id], "agreed", "K. Yu")
    assert review.progress(store) == (1, 3)


def test_deviation_log_has_the_dates_from_the_record(snap, store):
    move_visit(snap, U, "4", "2013-02-02")
    [f] = pipeline.run(snap, CHECKS, store, None)
    review.record(store, f.group_id, [f.candidate.id], "K. Yu")
    [row] = review.deviation_rows(store, snap)
    assert {k: row[k] for k in ("subject", "visit", "actual_date", "planned_date", "days_from_planned", "window_days",
                                "method", "approved_by")} == {
        "subject": U, "visit": "WEEK 2", "actual_date": "2013-02-02", "planned_date": "2013-01-23",
        "days_from_planned": 10, "window_days": 3, "method": "individual", "approved_by": "K. Yu"}


def test_exports_leave_out_carried_and_reopened_decisions(store, tmp_path, snap):
    a, b = r4("A", 9, 13), r4("B", 9, 13)
    for c in (a, b):
        g = put(store, "patient", [c], ["ask"])
        review.send_query(store, g.id, [c.id], "Please confirm.", "K. Yu")
    review.reopen(store, b.id, "K. Yu")
    assert [r["subject"] for r in review.query_rows(store)] == ["A"]
    new = Store(tmp_path / "next.db")
    new.import_decisions(store)
    new.save_finding(Finding(candidate=a, status="accepted"))
    assert review.query_rows(new) == [] and review.deviation_rows(new, snap) == []


def test_an_approved_query_survives_switching_its_check_off(snap, store):
    move_visit(snap, U, "4", "2013-02-02")
    [f] = pipeline.run(snap, CHECKS, store, None)
    g = store.groups()[0]
    review.send_query(store, g.id, g.flag_ids, g.draft_query, "K. Yu")
    pipeline.run(snap, [c for c in CHECKS if c.error_type != "R4"], store, None)
    assert [r["subject"] for r in review.query_rows(store)] == [U]


@pytest.mark.parametrize("kind, answers, kw, text", [
    ("patient", ["ask", "record"], {}, "Ask the site: 1 query"),
    ("patient", ["record", "dismiss"], {}, "Nothing to ask"),
    ("patient", ["dismiss", "dismiss"], {}, "LLM suggests dismissing"),
    ("patient", None, {"manual_review": True}, "Manual review"),
    ("patient", None, {"llm": False, "not_reviewed": True}, "Not reviewed by the LLM"),
    ("patient", None, {"llm": False}, "Rule-written"),
])
def test_suggestion(store, kind, answers, kw, text):
    g = put(store, kind, [r4("A", 9, 13), r4("A", 8, 12)], answers, **kw)
    assert review.suggestion(g, [store.finding(i) for i in g.flag_ids]) == text


def test_suggestion_ignores_decided_flags_and_names_the_lead_for_sites(store):
    a, b = r4("A", 9, 13), r4("A", 5, 9)
    g = put(store, "patient", [a, b], ["ask", "record"])
    review.send_query(store, g.id, [a.id], "Please confirm.", "K. Yu")
    assert review.suggestion(g, [store.finding(i) for i in g.flag_ids]) == "Nothing to ask"
    s = put(store, "site", [flag("S1", "701", level="site")], ["ask"])
    assert review.suggestion(s, [store.finding(i) for i in s.flag_ids]) == "Note to the monitoring lead"


def _drop(store, flag_id, verdict="drop"):
    f = store.finding(flag_id)
    store.save_finding(f.model_copy(update={
        "critic_verdict": verdict, "critic_reason": "The visit followed a hospital stay.",
        "status": "dropped_by_critic" if verdict == "drop" else "open"}))


def test_a_visit_the_critic_dropped_joins_the_nothing_to_ask_line(store):
    a, b = r4("A", 9, 13), r4("A", 5, 9)
    g = put(store, "patient", [a, b], ["ask", "record"])
    assert line(store, g) is None
    _drop(store, a.id)
    assert line(store, g) == "nothing_to_ask"
    assert review.record_line(store, "nothing_to_ask", "K. Yu") == 2
    assert line(store, store.group(g.id)) == "nothing_to_ask"      # decided ones included


def test_a_drop_the_citation_check_refused_keeps_the_group_out(store):
    a = r4("A", 9, 13)
    g = put(store, "patient", [a], ["ask"])
    _drop(store, a.id, "rejected")
    assert line(store, g) is None


def test_a_dropped_flag_of_another_type_is_never_bulk(store):
    c = flag("R6", "A")
    g = put(store, "patient", [c], ["ask"])
    _drop(store, c.id)
    assert line(store, g) is None


def test_list_reason_names_the_second_review_for_a_dropped_visit(store):
    a, b = r4("A", 9, 13), r4("A", 5, 9)
    g = put(store, "patient", [a, b], ["ask", "record"])
    _drop(store, a.id)
    assert review.list_reason(g, store.finding(b.id)) == "LLM reason."
    text = review.list_reason(g, store.finding(a.id))
    assert "The visit followed a hospital stay." in text and "first review wanted to ask" in text
