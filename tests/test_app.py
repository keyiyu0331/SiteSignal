"""The app, driven without a browser and without a key."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from sitesignal import review
from tests.test_pipeline import U, move_visit
from tests.test_workspace import old_run, open_ws, study  # noqa: F401  (fixture)

APP = str(Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py")
PAGES = ["Study setup", "Review queue", "Review list", "Group", "Site overview", "Export and audit trail"]


@pytest.fixture
def app(study, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SITESIGNAL_SNAPSHOTS", str(study.parent))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    def start(page="Study setup", **state):
        at = AppTest.from_file(APP, default_timeout=30)
        at.session_state["page"] = page
        for k, v in state.items():
            at.session_state[k] = v
        return ok(at.run())
    return start


def ok(at):
    assert not at.exception, at.exception
    return at


def button(at, label):
    return next(b for b in at.button if b.label == label)


def text(at):
    return " ".join(str(x.value) for x in [*at.markdown, *at.caption, *at.info, *at.warning, *at.success, *at.header])


def test_every_page_opens_before_and_after_a_run(app, study):  # noqa: F811
    for page in PAGES:
        app(page)
    ws = open_ws(study)
    ws.run(None)
    for page in PAGES:
        app(page, group_id=ws.store.groups()[0].id, line="small")


def test_setup_shows_the_preview_and_runs(app, study):  # noqa: F811
    open_ws(study)
    at = app("Study setup")
    assert "2 flags in 1 groups" in text(at)
    ok(button(at, "Run approved checks on this snapshot").click().run())
    assert at.header[0].value == "Review queue" and "0 of 2 flags decided" in text(at)


def test_run_then_record_all_moves_the_counter(app, study, snap):  # noqa: F811
    move_visit(snap, U, "4", "2013-01-27"), move_visit(snap, U, "5", "2013-02-06")     # 4 and 0 days late
    snap.save(study / "data")
    ws = open_ws(study)
    ws.run(None)
    at = app("Review queue")
    assert "0 of 1 flags decided" in text(at)
    ok(button(at, "Record all").click().run())
    assert "1 of 1 flags decided" in text(at)
    assert ws.store.decisions()[0]["method"] == "bulk: small deviations"


def test_send_is_disabled_after_unticking(app, study):  # noqa: F811
    ws = open_ws(study)
    ws.run(None)
    at = app("Group", group_id=ws.store.groups()[0].id)
    assert len(at.checkbox) == 2 and all(c.value for c in at.checkbox) and not button(at, "Send query").disabled
    ok(at.checkbox[0].uncheck().run())
    assert button(at, "Send query").disabled
    ok(at.text_area[0].set_value("About one visit.").run())
    assert not button(at, "Send query").disabled
    ok(button(at, "Send query").click().run())
    assert review.progress(ws.store) == (1, 2)


def test_send_query_appears_in_the_export(app, study):  # noqa: F811
    ws = open_ws(study)
    ws.run(None)
    at = app("Group", group_id=ws.store.groups()[0].id)
    ok(button(at, "Send query").click().run())
    assert at.header[0].value == "Review queue"              # nothing left in the group
    at = app("Export and audit trail")
    assert "Queries queued for export (1)" in " ".join(s.value for s in at.subheader)


def test_old_run_message_is_shown(app):
    old_run(Path("runs/tiny"))
    assert "earlier version" in text(app("Study setup"))


def test_text_boxes_are_reset_after_a_partial_decision(app, study):  # noqa: F811
    ws = open_ws(study)
    ws.run(None)
    at = app("Group", group_id=ws.store.groups()[0].id)
    ok(at.checkbox[0].uncheck().run())
    ok(at.text_area[0].set_value("About one visit only.").run())
    reason = next(t for t in at.text_input if t.label.startswith("Reason"))
    ok(reason.set_value("Reason for one visit.").run())
    ok(button(at, "Send query").click().run())
    ok(at.checkbox[0].check().run())                         # the flag that is left
    assert at.text_area[0].value != "About one visit only."
    assert next(t for t in at.text_input if t.label.startswith("Reason")).value == ""
    assert button(at, "Send query").disabled and button(at, "Close, no action").disabled


def test_review_list_opens_with_a_visit_the_critic_dropped(app, study):  # noqa: F811
    from sitesignal.llm.client import ReplayLLM
    from tests.test_pipeline import critic, judged
    ws = open_ws(study)
    rec = ws.snap.record(f"SV:{U}:3")
    cite = [{"recid": rec["RECID"], "field": "SVSTDTC", "value": rec["SVSTDTC"]}]
    ws.run(ReplayLLM({"judge": [judged("ask", "ask")], "critic": [critic(F1=("drop", cite), F2=("drop", cite))]}),
           workers=1)
    app("Review list", line="nothing_to_ask")
    at = app("Review queue")
    assert "second review" in text(at)
    ok(next(b for b in at.button if b.label == "Record all").click().run())
    assert review.progress(ws.store) == (2, 2)
