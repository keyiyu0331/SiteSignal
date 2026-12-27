"""SiteSignal reviewer app.

    streamlit run app/streamlit_app.py

Pages follow the workflow: approve checks -> run -> decide every flag, in groups -> export.
The rules about what a reviewer may do are in sitesignal/review.py; this file only draws.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pandas as pd
import streamlit as st

from sitesignal import review
from sitesignal.checks.protocol import validate_logic
from sitesignal.checks.site import SIMULATED, THRESHOLDS
from sitesignal.grouping import SMALL_DAYS
from sitesignal.llm import client as llm_client
from sitesignal.llm.propose_checks import can_approve
from sitesignal.review import undecided
from sitesignal.schemas import DECIDED, ERROR_TYPES, Finding, Group
from sitesignal.workspace import Workspace

st.set_page_config(page_title="SiteSignal", page_icon=":material/monitoring:", layout="wide")

HAS_KEY = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


# ---------------------------------------------------------------------------- workspace
def snapshot_dirs() -> list[Path]:
    root = Path(os.environ.get("SITESIGNAL_SNAPSHOTS", "snapshots"))
    return sorted(p for p in root.glob("*") if (p / "data" / "meta.json").exists())


@st.cache_resource(show_spinner="Loading snapshot...")
def workspace(path: str) -> Workspace:
    return Workspace(path)


def go(page: str, **state) -> None:
    st.session_state["goto"] = page  # applied before the page selector is drawn on the next run
    st.session_state["nonce"] = st.session_state.get("nonce", 0) + 1  # clears table selections
    st.session_state.update(state)
    st.rerun()


dirs = snapshot_dirs()
with st.sidebar:
    st.title("SiteSignal")
    st.caption("Central monitoring with human review")
    if not dirs:
        st.error("No snapshot found. Build one first:\n\n`python scripts/make_snapshot.py --cut-month 18 --seed 1`")
        st.stop()
    choice = st.selectbox("Snapshot", dirs, format_func=lambda p: p.name)
    ws = workspace(str(choice))
    reviewer = st.text_input("Reviewer", value=st.session_state.get("reviewer", "K. Yu"))
    st.session_state["reviewer"] = reviewer
    pages = ["Study setup", "Review queue", "Review list", "Group", "Site overview", "Export and audit trail"]
    if "goto" in st.session_state:
        st.session_state["page"] = st.session_state.pop("goto")
    page = st.radio("Page", pages, key="page")
    st.divider()
    st.caption(f"Data cut: **{ws.snap.cut_date:%Y-%m-%d}**  \n"
               f"{len(ws.snap['DM'])} subjects, {ws.snap['DM']['SITEID'].nunique()} sites  \n"
               f"Model: `{llm_client.MODEL}`, effort `{llm_client.EFFORT}`")
    if not HAS_KEY:
        st.warning("No API key set. Checks run with rule-written text only; the LLM steps are skipped.")

store, snap = ws.store, ws.snap
findings: list[Finding] = store.findings()


# ---------------------------------------------------------------------------- helpers
def record_table(recids: list[str], cited: dict[str, set[str]] | None = None) -> None:
    """Show records grouped by table, with cited fields highlighted."""
    by_table: dict[str, list[dict]] = {}
    for r in recids:
        rec = snap.record(r)
        if rec:
            by_table.setdefault(rec["TABLE"], []).append({k: v for k, v in rec.items() if k != "TABLE"})
    for table, rows in by_table.items():
        df = pd.DataFrame(rows)
        df = df.loc[:, (df != "").any()]

        def mark(row):
            fields = (cited or {}).get(row["RECID"], set())
            return ["background-color: #fff3bf; color: #1a1a1a" if c in fields else "" for c in row.index]

        st.caption(f"{table}  ({len(df)} record{'s' if len(df) != 1 else ''})")
        st.dataframe(df.style.apply(mark, axis=1), hide_index=True, width="stretch")


# ---------------------------------------------------------------------------- pages
def page_setup() -> None:
    st.header("Study setup")
    st.write("Checks are rules that code runs over the data. **Only approved checks run.** "
             "Protocol checks are proposed by the LLM from the protocol text and wait here for your decision.")

    checks = store.checks()
    protocol = [c for c in checks if c.kind == "protocol"]

    st.subheader("1. Protocol checks")
    c1, c2, _ = st.columns([2, 2, 3])
    if c1.button("Propose checks from the protocol (LLM)", disabled=not HAS_KEY, type="primary",
                 help=None if HAS_KEY else "Needs an Anthropic API key in the environment."):
        from sitesignal.data.protocol_text import protocol_text
        with st.spinner("Reading the protocol (about 40,000 tokens). This takes a minute or two..."):
            try:
                proposed = ws.propose_protocol_checks(ws.llm(), protocol_text())
                st.success(f"{len(proposed)} checks proposed. Review them below.")
            except llm_client.LLMError as e:
                st.error(f"The proposal step failed: {e}")
        st.rerun()
    if c2.button("Load the hand-written reference checks"):
        ws.use_reference_protocol_checks(reviewer)
        st.rerun()

    if not protocol:
        st.info("No protocol checks yet. Propose them with the LLM, or load the reference set.")
    for c in protocol:
        icon = {"approved": ":material/check_circle:", "rejected": ":material/cancel:",
                "proposed": ":material/pending:"}[c.status]
        with st.expander(f"{c.error_type} · {c.title} · **{c.status}**", icon=icon, expanded=c.status == "proposed"):
            st.markdown(f"**Rule.** {c.rule}")
            if c.protocol_quote:
                verified = {True: ":green-badge[Quote found in protocol]",
                            False: ":red-badge[Quote NOT found in protocol]", None: ""}[c.quote_verified]
                st.markdown(f"**Protocol, section {c.protocol_section}.** {verified}")
                st.markdown("> " + c.protocol_quote)
            st.caption(f"Source: {c.source}")
            for q in c.open_questions:
                st.warning(q, icon=":material/help:")
            logic_text = st.text_area("Logic the code will run (editable)", json.dumps(c.logic, indent=2),
                                      key=f"logic-{c.id}", height=180)
            try:
                logic = json.loads(logic_text)
                problems = validate_logic(logic, snap.tables) if logic.get("type") != "not_executable" else ["not executable"]
            except json.JSONDecodeError as e:
                logic, problems = c.logic, [f"invalid JSON: {e}"]
            if problems and logic.get("type") != "not_executable":
                st.error("This logic cannot run: " + "; ".join(problems))
            b1, b2, _ = st.columns([1, 1, 5])
            edited = c.model_copy(update={"logic": logic})
            if b1.button("Approve", key=f"ap-{c.id}", type="primary", disabled=bool(problems)):
                store.decide_check(edited, "approved", reviewer)
                st.rerun()
            if b2.button("Reject", key=f"rj-{c.id}"):
                store.decide_check(edited, "rejected", reviewer)
                st.rerun()

    st.subheader("2. Standard and site checks")
    st.caption("These apply to any study. They are approved by default and can be switched off.")
    rows = [c for c in checks if c.kind != "protocol"]
    table = pd.DataFrame([{"On": c.status == "approved", "Type": c.error_type, "Check": c.title,
                           "Rule": c.rule, "Scope": c.kind} for c in rows])
    edited = st.data_editor(table, hide_index=True, width="stretch", disabled=["Type", "Check", "Rule", "Scope"],
                            key="std-checks")
    for c, on in zip(rows, edited["On"]):
        want = "approved" if on else "rejected"
        if c.status != want:
            store.decide_check(c, want, reviewer)

    st.subheader("3. Run")
    approved = [c for c in store.checks() if c.status == "approved"]
    pending = [c for c in store.checks() if c.status == "proposed"]
    st.write(f"**{len(approved)}** checks approved"
             + (f", **{len(pending)}** still waiting for a decision (they will not run)." if pending else "."))
    if ws.old_run_dir:
        st.info(f"Results in `{ws.old_run_dir}` were made by an earlier version and are not shown. "
                "Run the checks again; the old files are kept.")
    k1, k2, _ = st.columns([2, 2, 3])
    use_llm = k1.toggle("Use the LLM steps (judge, citation check, critic)", value=HAS_KEY, disabled=not HAS_KEY)
    limit = k2.number_input("Overall limit (testing)", 0, 5000, 0,
                            help="Groups sent to the LLM, highest priority first. 0 means no limit.")
    if approved:
        p = preview()
        st.write(f"**{p.flags} flags in {p.groups} groups.** "
                 + (f"{p.llm_groups} groups go to the LLM, about ${p.dollars:.2f}"
                    + (f" without the limit of {limit}." if limit else ".") if use_llm else "No LLM call will be made."))
    if st.button("Run approved checks on this snapshot", type="primary", disabled=not approved):
        bar = st.progress(0.0, "Detecting...")
        ws.run(ws.llm() if use_llm else None, max_llm_groups=int(limit) or None,
               progress=lambda d, t: bar.progress(d / max(t, 1), f"{d} of {t} groups reviewed"))
        bar.empty()
        go("Review queue")


def preview():
    """Detection takes a few seconds, so keep the result until something it depends on changes."""
    key = (str(ws.run_dir.resolve()), [c.model_dump_json() for c in store.checks()], len(store.decisions()),
           len(store.separated()), store.result_count())
    if st.session_state.get("preview_key") != key:
        with st.spinner("Counting flags..."):
            st.session_state["preview"] = ws.preview()
        st.session_state["preview_key"] = key
    return st.session_state["preview"]


# ---------------------------------------------------------------------------- review pages
def type_name(etype: str) -> str:
    return f"{etype} {ERROR_TYPES.get(etype, '')}".strip()


def unit_name(g: Group) -> str:
    return g.usubjid or f"Site {g.siteid}"


def finish(message: str, group_id: str | None = None) -> None:
    """After an action: stay on the group while it has undecided flags, else return to the queue."""
    st.session_state["flash"] = message
    if group_id and undecided(review.flags_by_group(store).get(group_id, [])):
        st.rerun()
    go("Review queue")


def attempt(action, *args, **kw):
    """Run a reviewer action; a refused one (for example, on an outdated page) is shown, not raised."""
    try:
        return action(*args, **kw)
    except ValueError as e:
        st.error(str(e))
        st.stop()


def page_queue() -> None:
    st.header("Review queue")
    if not findings:
        st.info("No flags yet. Approve checks and run them on the Study setup page.")
        return
    decided, total = review.progress(store)
    st.markdown(f"**{decided} of {total} flags decided**")
    st.progress(decided / total)

    show = st.radio("Show", ["To decide", "Decided"], horizontal=True, label_visibility="collapsed")
    f1, f2, f3 = st.columns([2, 1, 2])
    types = f1.multiselect("Check type", sorted({f.candidate.error_type for f in findings}), format_func=type_name)
    sites = f2.multiselect("Site", sorted({f.candidate.siteid for f in findings}))
    text = f3.text_input("Search subject or text").strip().lower()
    if show == "Decided":
        queue_decided(types, sites, text)
        return

    by_group, groups = review.flags_by_group(store), store.groups()
    filtered = bool(types or sites or text)
    if not filtered:
        for line, title in review.LINES.items():
            members = review.line_members(store, line)
            if members:
                bulk_row(line, title, [f for _, fs in members for f in fs])
    rows = []
    for g in groups:
        fs = by_group.get(g.id, [])
        todo = undecided(fs)
        if not todo or (review.bulk_line(g, fs) and not (filtered and g.kind != "small_deviations")):
            continue
        if ((types and g.error_type not in types) or (sites and g.siteid not in sites)
                or (text and text not in (g.usubjid or "").lower() and text not in g.explanation.lower())):
            continue
        rows.append({"id": g.id, "Subject or site": unit_name(g), "Check type": type_name(g.error_type),
                     "Flags": len(todo), "Suggestion": review.suggestion(g, fs),
                     "Note": {"odd_one_out": "Odd one out", "separated": "Pulled out by reviewer"}.get(g.kind, ""),
                     "Summary": g.explanation.replace("\n", " ")})
    st.markdown("##### Open one by one")
    if not rows:
        st.caption("Nothing left to open." if not filtered else "Nothing matches the filters.")
        return
    st.caption(f"{len(rows)} groups, highest priority first. Select a row to open it."
               + (" While a filter is on, the bulk lines are hidden; small visit deviations are listed only there."
                  if filtered else ""))
    df = pd.DataFrame(rows)
    event = st.dataframe(df.drop(columns="id"), hide_index=True, width="stretch", height=520,
                         on_select="rerun", selection_mode="single-row",
                         key=f"queue-{st.session_state.get('nonce', 0)}",
                         column_config={"Suggestion": st.column_config.TextColumn(width=170),
                                        "Note": st.column_config.TextColumn(width=130),
                                        "Summary": st.column_config.TextColumn(width="large")})
    if event.selection.rows:
        go("Group", group_id=df.iloc[event.selection.rows[0]]["id"])


def bulk_row(line: str, title: str, flags: list[Finding]) -> None:
    with st.container(border=True):
        a, b, c = st.columns([5, 1, 1], vertical_alignment="center")
        why = (f"Each visit is at most {SMALL_DAYS} days outside its window, for every flagged visit of the patient. "
               "The LLM did not read these." if line == "small"
               else "The LLM read each patient's visit dates and found nothing that suggests an error.")
        overruled = sum(f.critic_verdict == "drop" for f in flags)
        if overruled:
            why += (f" For {overruled} of these visits the first review wanted to ask the site and the second review "
                    "found a record that answers it; the list shows the reason.")
        a.markdown(f"**{title}** · {len({f.candidate.usubjid for f in flags})} patients, {len(flags)} flags  \n{why}")
        if b.button("Record all", key=f"all-{line}", type="primary",
                    help="Writes every flag to the deviation log. No query is sent. You can reopen a flag later."):
            n = attempt(review.record_line, store, line, reviewer)
            finish(f"{n} visits recorded as deviations.")
        if c.button("Review list", key=f"list-{line}"):
            go("Review list", line=line)


def queue_decided(types, sites, text) -> None:
    label = {"accepted": "Query queued", "recorded": "Recorded as deviation", "rejected": "Closed, no action",
             "suppressed": "Closed in an earlier run"}
    last = store.latest_decisions()
    rows = [{"id": f.candidate.id, "Subject or site": f.candidate.usubjid or f"Site {f.candidate.siteid}",
             "Check type": type_name(f.candidate.error_type), "Decision": label[f.status],
             "By": last.get(f.candidate.id, {}).get("reviewer", ""),
             "Reason": last.get(f.candidate.id, {}).get("reason", ""), "Flag": f.candidate.summary}
            for f in findings if f.status in DECIDED
            and (not types or f.candidate.error_type in types) and (not sites or f.candidate.siteid in sites)
            and (not text or text in (f.candidate.usubjid or "").lower() or text in f.candidate.summary.lower())]
    if not rows:
        st.caption("No decided flags to show.")
        return
    df = pd.DataFrame(rows)
    event = st.dataframe(df.drop(columns="id"), hide_index=True, width="stretch", height=520, on_select="rerun",
                         selection_mode="multi-row", key=f"decided-{st.session_state.get('nonce', 0)}")
    picked = [df.iloc[i]["id"] for i in event.selection.rows]
    if st.button(f"Reopen selected ({len(picked)})", disabled=not picked):
        for i in picked:
            attempt(review.reopen, store, i, reviewer)
        finish(f"{len(picked)} flags reopened.")


def page_list() -> None:
    st.header("Review list")
    line = st.session_state.get("line")
    members = review.line_members(store, line) if line else []
    if not members:
        st.info("Nothing in this list. Open it from the Review queue.")
        return
    if st.button("Back to queue", icon=":material/arrow_back:"):
        go("Review queue")
    st.subheader(review.LINES[line])
    st.caption("Tick a visit to pull it out, for example if its date looks mistyped. It then gets its own group, "
               "where you can write a query.")
    rows = [{"Pull out": False, "id": f.candidate.id, "Subject": f.candidate.usubjid, "Site": f.candidate.siteid,
             "Visit date": f.candidate.summary, "Days from plan": f.candidate.facts["days_from_planned"],
             "Allowed": f.candidate.facts["window_days"],
             **({"LLM's reason": review.list_reason(g, f)} if line == "nothing_to_ask" else {})}
            for g, fs in sorted(members, key=lambda m: m[0].usubjid or "")
            for f in sorted(fs, key=lambda f: (f.candidate.usubjid, f.candidate.recids[0]))]
    df = pd.DataFrame(rows)
    edited = st.data_editor(df, hide_index=True, width="stretch", height=560, disabled=list(df.columns[1:]),
                            key=f"list-{line}-{st.session_state.get('nonce', 0)}",
                            column_config={"id": None, "Visit date": st.column_config.TextColumn(width="large"),
                                           "LLM's reason": st.column_config.TextColumn(width="large")})
    picked = list(edited.loc[edited["Pull out"], "id"])
    a, b, _ = st.columns([2, 2, 4])
    if a.button(f"Review separately ({len(picked)})", disabled=not picked):
        attempt(review.separate, store, picked, reviewer)
        finish(f"{len(picked)} visits moved to the list below, one group per patient.")
    if b.button("Record all", type="primary", disabled=bool(picked),
                help="Pull out the ticked visits first, or untick them." if picked else None):
        n = attempt(review.record_line, store, line, reviewer)
        finish(f"{n} visits recorded as deviations.")


def flag_note(f: Finding) -> str:
    out = []
    if f.status in DECIDED:
        out.append(":green-badge[" + {"accepted": "Query queued", "recorded": "Recorded"}.get(f.status, "Closed") + "]")
    if f.answer:
        colour, label = {"ask": ("orange", "LLM: ask the site"), "record": ("blue", "LLM: nothing to ask"),
                         "dismiss": ("gray", "LLM: dismiss")}[f.answer]
        out.append(f":{colour}-badge[{label}]")
    if f.critic_verdict != "not_run":
        out.append({"keep": ":green-badge[Critic: keep]", "downgrade": ":orange-badge[Critic: less serious]",
                    "drop": ":red-badge[Critic: drop]",
                    "rejected": ":orange-badge[Critic's verdict not confirmed, ignored]"}[f.critic_verdict])
    return " ".join(out)


def page_group() -> None:
    st.header("Group")
    g = store.group(st.session_state.get("group_id") or "")
    if g is None or g.kind == "small_deviations":
        st.info("Select a group in the Review queue.")
        return
    if st.button("Back to queue", icon=":material/arrow_back:"):
        go("Review queue")
    flags = [store.finding(i) for i in g.flag_ids]
    if g.error_type == "R4":   # visits in date order
        flags.sort(key=lambda f: (snap.record(f.candidate.recids[0]) or {}).get("SVSTDTC", ""))
    todo = undecided(flags)
    st.subheader(f"{unit_name(g)} · {type_name(g.error_type)}")
    tags = [":green-badge[Explained by LLM]" if g.explained_by == "llm" else ":gray-badge[Rule-written text]"]
    if g.kind == "odd_one_out":
        tags.append(":orange-badge[Odd one out: far from this patient's other visits]")
    if g.kind == "separated":
        tags.append(":blue-badge[Pulled out by reviewer]")
    if g.manual_review:
        tags.append(":red-badge[Manual review]")
    if g.not_reviewed:
        tags.append(":orange-badge[Not reviewed by the LLM]")
    if g.error_type in SIMULATED:
        tags.append(":violet-badge[Simulated operational data]")
    st.markdown(" ".join(tags) + (f" · site {g.siteid}" if g.usubjid else ""))
    if g.manual_review:
        st.error("The LLM's text failed the checks on two attempts and was replaced by rule-written text. "
                 "Problems found: " + " | ".join(g.citation_errors))

    left, right = st.columns([3, 2])
    with left:
        st.markdown(f"##### Flags ({len(flags)})")
        # Ticked at first: what the LLM wants to ask, or everything if it asked nothing useful here.
        asked = {f.candidate.id for f in todo if f.answer == "ask" and f.status == "open"}
        everything = g.kind == "separated" or all(f.answer is None for f in flags) or not asked
        ticked = []
        for f in flags:
            fid = f.candidate.id
            tick, body, undo = st.columns([1, 13, 3])
            note = f"  \nSecond review: {f.critic_reason}" if f.critic_reason else ""
            body.markdown(f"{f.candidate.summary}  \n{flag_note(f)}{note}")
            if f.status in DECIDED:
                if undo.button("Reopen", key=f"reopen-{fid}"):
                    attempt(review.reopen, store, fid, reviewer)
                    st.rerun()
            elif tick.checkbox(f.candidate.summary, value=everything or fid in asked, key=f"tick-{g.id}-{fid}",
                               label_visibility="collapsed"):
                ticked.append(fid)
        st.markdown("##### What was found")
        st.write(g.explanation.replace("\n", "  \n"))
        st.markdown("##### Evidence")
        cited: dict[str, set[str]] = {}
        for cit in [*g.citations, *(c for f in flags for c in f.critic_citations)]:
            cited.setdefault(cit.recid, set()).add(cit.field)
        st.caption("Records these flags are about. Highlighted cells are the fields cited; code compared each "
                   "with the data.")
        recids = list(dict.fromkeys(r for f in flags for r in f.candidate.recids))
        record_table(recids, cited)
        extra = [r for r in cited if r not in recids]
        if extra:
            st.caption("Other records cited")
            record_table(extra, cited)
        with st.expander("Computed by code"):
            st.json([{"flag": f.candidate.summary, **f.candidate.facts} for f in flags], expanded=False)

    with right:
        if not todo:
            st.success("Every flag of this group is decided.")
        else:
            group_actions(g, ticked)

    history = [d for d in store.decisions() if d["finding_id"] in set(g.flag_ids)]
    if history:
        st.markdown("##### Decisions")
        st.dataframe(pd.DataFrame(history)[["decided_at", "reviewer", "decision", "reason", "query_id", "finding_id"]],
                     hide_index=True, width="stretch")
    trace(g)


def group_actions(g: Group, ticked: list[str]) -> None:
    st.markdown("##### " + ("Note to the monitoring lead" if g.kind == "site" else "Query to the site"))
    if not g.draft_query:
        st.info("No query was drafted. You can still write one, or use Redraft." if HAS_KEY
                else "No query was drafted. You can still write one.")
    # A new draft or a decision empties the boxes: text written for some flags must not reach the others.
    left = [f.candidate.id for f in undecided(review.flags_by_group(store).get(g.id, []))]
    version = hashlib.sha1(repr((g.draft_query, g.query_covers, left)).encode()).hexdigest()[:8]
    text = st.text_area("Draft (editable)", g.draft_query, height=220, key=f"q-{g.id}-{version}")
    sendable = review.can_send(g, text, ticked)
    if ticked and text.strip() and not sendable:
        st.warning("The draft was written for a different selection of flags. Edit it"
                   + (" or press Redraft" if HAS_KEY else "") + " before sending.")
    st.caption(f"Applies to the {len(ticked)} ticked flags. Their records are attached to the query by code.")
    a, b = st.columns(2)
    if a.button("Send query", type="primary", disabled=not sendable, width="stretch",
                help="Queues the query for export to the EDC system. Nothing is sent to the site."):
        attempt(review.send_query, store, g.id, ticked, text, reviewer)
        finish("Query queued for export.", g.id)
    if g.error_type == "R4" and b.button("Record as deviation", disabled=not ticked, width="stretch",
                                         help="Writes the ticked visits to the deviation log. No query."):
        attempt(review.record, store, g.id, ticked, reviewer)
        finish(f"{len(ticked)} visits recorded as deviations.", g.id)
    reason = st.text_input("Reason (required to close)", key=f"reason-{g.id}-{version}")
    if st.button("Close, no action", disabled=not ticked or not reason.strip(), width="stretch"):
        attempt(review.close, store, g.id, ticked, reason, reviewer)
        finish(f"{len(ticked)} flags closed.", g.id)
    c, d = st.columns(2)
    if c.button("Redraft", disabled=not HAS_KEY or not ticked, width="stretch",
                help="One LLM call: writes the query again for the ticked flags."):
        with st.spinner("Writing the query..."):
            ws.redraft(ws.llm(), g.id, ticked)
        st.rerun()
    if d.button("Ask the LLM", disabled=not HAS_KEY, width="stretch",
                help="Sends the undecided flags of this group to the LLM now, one or more calls."):
        with st.spinner("The LLM is reading this group..."):
            ws.ask_llm(ws.llm(), g.id)
        for fid in g.flag_ids:          # ticks follow the new answers
            st.session_state.pop(f"tick-{g.id}-{fid}", None)
        st.rerun()


def trace(g: Group) -> None:
    calls = store.llm_calls(g.id)
    st.markdown("##### Trace")
    if not calls:
        st.caption("No LLM call is logged under this group.")
    for call in calls:
        label = (f"{call['step']} · {call['prompt_version']} · {call['model']} · "
                 f"{call['input_tokens']} in / {call['output_tokens']} out · {call['seconds']} s"
                 + (f" · FAILED: {call['error']}" if call["error"] else ""))
        with st.expander(label):
            st.caption(f"Called {call['called_at']}, effort {call['effort']}")
            st.text("Input"); st.code(call["input"], language="json")
            st.text("Output"); st.code(call["output"] or "(none)", language="json")


def page_sites() -> None:
    st.header("Site overview")
    stat = snap["SITESTAT"].copy()
    site_findings = [f for f in findings if f.candidate.level == "site"]
    flagged = {}
    for f in site_findings:
        if f.status in ("open", "accepted"):   # not dismissed, dropped or closed
            flagged.setdefault(f.candidate.siteid, []).append(f.candidate.error_type)
    stat.insert(1, "Signals", stat["SITEID"].map(lambda s: ", ".join(sorted(flagged.get(s, [])))))
    for col in stat.columns:
        if col not in ("RECID", "SITEID", "Signals"):
            stat[col] = pd.to_numeric(stat[col], errors="coerce")
    st.caption(f"Sites with fewer than {THRESHOLDS['min_subjects']} subjects are shown but never flagged.")

    st.subheader("Clinical data")
    clinical = ["SITEID", "Signals", "N_SUBJECTS", "AE_COUNT", "AE_PER_SUBJECT_MONTH", "AE_RATE_RATIO",
                "BP_SHARE_ENDING_0_OR_5", "SYSBP_WITHIN_SUBJECT_SD"]
    st.dataframe(stat[clinical].rename(columns={
        "SITEID": "Site", "N_SUBJECTS": "Subjects", "AE_COUNT": "Adverse events",
        "AE_PER_SUBJECT_MONTH": "AEs per subject-month", "AE_RATE_RATIO": "AE rate vs other sites",
        "BP_SHARE_ENDING_0_OR_5": "BP values ending in 0 or 5", "SYSBP_WITHIN_SUBJECT_SD": "Systolic spread within subject"}),
        hide_index=True, width="stretch",
        column_config={"BP values ending in 0 or 5": st.column_config.NumberColumn(format="percent")})

    if "FORMS_ENTERED" in stat.columns:
        st.subheader("Operational data")
        st.warning("**Simulated.** No public dataset has entry times, query logs or audit trails. These "
                   "figures come from a generator with fixed distributions and are not calibrated to real "
                   "studies. They show that the mechanism works, not how often such problems occur.",
                   icon=":material/science:")
        ops = ["SITEID", "FORMS_ENTERED", "ENTRY_DELAY_MEDIAN_DAYS", "QUERIES_PER_100_FORMS",
               "QUERY_RESPONSE_MEDIAN_DAYS", "LATE_EDITS_PER_100_FORMS"]
        st.dataframe(stat[ops].rename(columns={
            "SITEID": "Site", "FORMS_ENTERED": "Forms entered", "ENTRY_DELAY_MEDIAN_DAYS": "Median entry delay (days)",
            "QUERIES_PER_100_FORMS": "Queries per 100 forms", "QUERY_RESPONSE_MEDIAN_DAYS": "Median query response (days)",
            "LATE_EDITS_PER_100_FORMS": "Edits >30 days after entry, per 100 forms"}), hide_index=True, width="stretch")

    if "VISITS_CHECKED" in stat.columns:
        st.subheader("Visits outside the protocol window")
        cols = ["SITEID", "VISITS_CHECKED", "VISITS_OUT_OF_WINDOW", "VISITS_OUT_OF_WINDOW_SHARE", "SUBJECTS_OUT_OF_WINDOW"]
        st.dataframe(stat[cols].rename(columns={
            "SITEID": "Site", "VISITS_CHECKED": "Visits checked", "VISITS_OUT_OF_WINDOW": "Outside the window",
            "VISITS_OUT_OF_WINDOW_SHARE": "Share outside", "SUBJECTS_OUT_OF_WINDOW": "Subjects affected"}),
            hide_index=True, width="stretch",
            column_config={"Share outside": st.column_config.NumberColumn(format="percent")})

    st.subheader("Site-level flags")
    if not site_findings:
        st.caption("None.")
        return
    df = pd.DataFrame([{"id": f.group_id, "Site": f.candidate.siteid, "Signal": type_name(f.candidate.error_type),
                        "Status": "Decided" if f.status in DECIDED else "To decide", "Summary": f.candidate.summary}
                       for f in site_findings])
    event = st.dataframe(df.drop(columns="id"), hide_index=True, width="stretch", on_select="rerun",
                         selection_mode="single-row", key=f"site-table-{st.session_state.get('nonce', 0)}",
                         column_config={"Summary": st.column_config.TextColumn(width="large")})
    if event.selection.rows:
        group_id = df.iloc[event.selection.rows[0]]["id"]
        if group_id:
            go("Group", group_id=group_id)
        st.caption("Decided in an earlier run. Find it in the Review queue under Decided.")


def csv_table(rows: list[dict], label: str, filename: str) -> None:
    if rows:
        df = pd.DataFrame(rows)
        st.dataframe(df, hide_index=True, width="stretch")
        st.download_button(label, df.to_csv(index=False), filename, "text/csv", type="primary")


def page_export() -> None:
    st.header("Export and audit trail")
    queries, deviations = review.query_rows(store), review.deviation_rows(store, snap)
    st.caption("Only decisions made in this run are listed. Decisions carried over from an earlier snapshot were "
               "exported with that run.")
    st.subheader(f"Queries queued for export ({len(queries)})")
    st.caption("SiteSignal does not contact sites; the data manager loads this file into the EDC system.")
    csv_table(queries, "Download queries (CSV)", "sitesignal_queries.csv")
    st.subheader(f"Deviation log ({len(deviations)})")
    st.caption("Visits recorded as protocol deviations without a query.")
    csv_table(deviations, "Download deviation log (CSV)", "sitesignal_deviations.csv")
    st.subheader("Reviewer decisions")
    d = store.decisions()
    st.dataframe(pd.DataFrame(d) if d else pd.DataFrame(columns=["decided_at", "reviewer", "decision"]),
                 hide_index=True, width="stretch")
    st.subheader("LLM usage")
    usage = store.usage()
    cols = st.columns(4)
    cols[0].metric("Calls", usage["calls"])
    cols[1].metric("Input tokens", f"{usage['input_tokens']:,}")
    cols[2].metric("Output tokens", f"{usage['output_tokens']:,}")
    cols[3].metric("Failed calls", usage["failed_calls"])
    st.caption("Every call is stored with its model, prompt version, full input and full output; "
               "open a group to see its trace.")


if "flash" in st.session_state:
    st.toast(st.session_state.pop("flash"), icon=":material/check:")
{"Study setup": page_setup, "Review queue": page_queue, "Review list": page_list, "Group": page_group,
 "Site overview": page_sites, "Export and audit trail": page_export}[page]()
