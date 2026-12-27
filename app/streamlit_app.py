"""SiteSignal reviewer app.

    streamlit run app/streamlit_app.py

Pages follow the workflow: approve checks -> run -> review findings -> export queries.
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pandas as pd
import streamlit as st

from sitesignal.checks.protocol import validate_logic
from sitesignal.checks.site import SIMULATED, THRESHOLDS
from sitesignal.llm import client as llm_client
from sitesignal.llm.propose_checks import can_approve
from sitesignal.schemas import ERROR_TYPES, Check, Finding
from sitesignal.workspace import Workspace

st.set_page_config(page_title="SiteSignal", page_icon=":material/monitoring:", layout="wide")

STATUS_LABEL = {
    "open": "Open", "accepted": "Accepted (query queued)", "rejected": "Rejected",
    "not_issue": "Not an issue (LLM)", "dropped_by_critic": "Dropped by critic",
    "suppressed": "Rejected earlier",
}
HAS_KEY = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


# ---------------------------------------------------------------------------- workspace
def snapshot_dirs() -> list[Path]:
    root = Path(os.environ.get("SITESIGNAL_SNAPSHOTS", "snapshots"))
    return sorted(p for p in root.glob("*") if (p / "data" / "meta.json").exists())


@st.cache_resource(show_spinner="Loading snapshot...")
def workspace(path: str) -> Workspace:
    ws = Workspace(path)
    if "SITESTAT" not in ws.snap.tables:
        from sitesignal.checks.site import site_statistics
        site_statistics(ws.snap)
    return ws


def go(page: str, finding_id: str | None = None) -> None:
    st.session_state["goto"] = page  # applied before the page selector is drawn on the next run
    st.session_state["nonce"] = st.session_state.get("nonce", 0) + 1  # clears table selections
    if finding_id:
        st.session_state["finding_id"] = finding_id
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
    pages = ["Study setup", "Findings queue", "Finding detail", "Site overview", "Export and audit trail"]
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


def badges(f: Finding) -> str:
    out = [f":blue-badge[{STATUS_LABEL[f.status]}]"]
    out.append(":green-badge[Explained by LLM]" if f.explained_by == "llm" else ":gray-badge[Rule-written text]")
    if f.manual_review:
        out.append(":red-badge[Manual review: citation check failed twice]")
    if f.critic_verdict not in ("not_run",):
        colour = {"keep": "green", "downgrade": "orange", "drop": "red", "rejected": "orange"}[f.critic_verdict]
        label = {"keep": "Critic: keep", "downgrade": "Critic: downgrade", "drop": "Critic: drop",
                 "rejected": "Critic verdict rejected by citation check"}[f.critic_verdict]
        out.append(f":{colour}-badge[{label}]")
    if f.candidate.error_type in SIMULATED:
        out.append(":violet-badge[Simulated operational data]")
    return " ".join(out)


def findings_frame(items: list[Finding]) -> pd.DataFrame:
    return pd.DataFrame([{
        "ID": f.candidate.id, "Priority": round(f.candidate.priority, 2),
        "Type": f"{f.candidate.error_type} {ERROR_TYPES.get(f.candidate.error_type, '')}",
        "Site": f.candidate.siteid, "Subject": f.candidate.usubjid or "(site level)",
        "Status": STATUS_LABEL[f.status],
        "Text by": "LLM" if f.explained_by == "llm" else "Rule",
        "Critic": f.critic_verdict.replace("_", " "),
        "Manual review": f.manual_review,
        "Summary": f.explanation or f.candidate.summary,
    } for f in items])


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
    k1, k2, k3 = st.columns([2, 2, 3])
    use_llm = k1.toggle("Use the LLM steps (judge, citation check, critic)", value=HAS_KEY, disabled=not HAS_KEY)
    cap = k2.number_input("LLM-reviewed candidates per check type", 1, 500, 20,
                          help="Highest priority first. The rest keep the rule-written text.")
    if st.button("Run approved checks on this snapshot", type="primary", disabled=not approved):
        bar = st.progress(0.0, "Detecting...")
        result = ws.run(ws.llm() if use_llm else None, max_llm_per_type=int(cap),
                        progress=lambda d, t: bar.progress(d / max(t, 1), f"{d} of {t} candidates"))
        bar.empty()
        st.success(f"{len(result)} findings stored.")
        go("Findings queue")


def page_queue() -> None:
    st.header("Findings queue")
    if not findings:
        st.info("No findings yet. Approve checks and run them on the Study setup page.")
        return
    counts = pd.Series([f.status for f in findings]).value_counts()
    cols = st.columns(6)
    for col, (label, key) in zip(cols, [("Open", "open"), ("Accepted", "accepted"), ("Rejected", "rejected"),
                                        ("Not an issue (LLM)", "not_issue"),
                                        ("Dropped by critic", "dropped_by_critic")]):
        col.metric(label, int(counts.get(key, 0)))
    cols[5].metric("Need manual review", sum(f.manual_review for f in findings))

    f1, f2, f3, f4 = st.columns([2, 2, 1, 2])
    statuses = f1.multiselect("Status", list(STATUS_LABEL), default=["open"], format_func=STATUS_LABEL.get)
    types = f2.multiselect("Check type", sorted({f.candidate.error_type for f in findings}),
                           format_func=lambda t: f"{t} {ERROR_TYPES.get(t, '')}")
    sites = f3.multiselect("Site", sorted({f.candidate.siteid for f in findings}))
    text = f4.text_input("Search subject or text")
    shown = [f for f in findings
             if (not statuses or f.status in statuses) and (not types or f.candidate.error_type in types)
             and (not sites or f.candidate.siteid in sites)
             and (not text or text.lower() in (f.candidate.usubjid or "").lower()
                  or text.lower() in (f.explanation + f.candidate.summary).lower())]
    st.caption(f"{len(shown)} of {len(findings)} findings, highest priority first. "
               "Findings the LLM judged not an issue or the critic dropped stay visible under their status. "
               "Select a row to open it.")
    if not shown:
        return
    df = findings_frame(shown)
    event = st.dataframe(df.drop(columns="ID"), hide_index=True, width="stretch", height=560,
                         on_select="rerun", selection_mode="single-row", key=f"queue-table-{st.session_state.get('nonce', 0)}",
                         column_config={"Summary": st.column_config.TextColumn(width="large")})
    if event.selection.rows:
        go("Finding detail", df.iloc[event.selection.rows[0]]["ID"])


def page_detail() -> None:
    st.header("Finding detail")
    fid = st.session_state.get("finding_id")
    f = store.finding(fid) if fid else None
    if f is None:
        st.info("Select a finding in the Findings queue.")
        return
    c = f.candidate
    if st.button("Back to queue", icon=":material/arrow_back:"):
        go("Findings queue")
    st.subheader(f"{c.error_type} · {ERROR_TYPES.get(c.error_type, '')}")
    st.markdown(f"**{'Site ' + c.siteid if c.level == 'site' else 'Subject ' + (c.usubjid or '')}**"
                + (f" · site {c.siteid}" if c.level != "site" else "") + f" · `{c.id}`")
    st.markdown(badges(f))

    left, right = st.columns([3, 2])
    with left:
        st.markdown("##### What was found")
        st.write(f.explanation or c.summary)
        if f.explained_by == "llm":
            with st.expander("Rule-written summary (from the check itself)"):
                st.write(c.summary)
        if f.manual_review:
            st.error("The LLM's citations could not be confirmed on two attempts, so its text was discarded. "
                     "The text shown is written by the rule. Problems found: " + " | ".join(f.citation_errors))
        if f.critic_verdict != "not_run":
            st.markdown("##### Second review (critic)")
            st.write(f.critic_reason)
            if f.critic_verdict == "rejected":
                st.warning("The critic's verdict cited records that could not be confirmed, so it was not applied.")

        st.markdown("##### Evidence")
        cited: dict[str, set[str]] = {}
        for cit in list(f.citations) + list(f.critic_citations):
            cited.setdefault(cit.recid, set()).add(cit.field)
        st.caption("Records this finding is about. Highlighted cells are the fields cited; each was "
                   "confirmed against the data by code.")
        record_table(c.recids[:12], cited)
        extra = [r for r in cited if r not in c.recids]
        if extra:
            st.caption("Other records cited")
            record_table(extra, cited)
        if c.facts:
            st.caption("Computed by code")
            st.json(c.facts, expanded=False)

    with right:
        st.markdown("##### Query to the site")
        if f.status == "not_issue":
            st.info("The LLM judged this not an issue, so no query was drafted. You can still raise one.")
        query = st.text_area("Draft (editable)", f.draft_query, height=200, key=f"q-{c.id}")
        reason = st.text_input("Reason (required to reject)", key=f"r-{c.id}")
        a, b, d = st.columns(3)
        if a.button("Accept", type="primary", disabled=not query.strip() or f.status == "accepted",
                    help="Queues the query for export to the EDC system. Nothing is sent to the site."):
            store.decide(c.id, "accepted", reviewer, query_text=query.strip())
            st.rerun()
        if b.button("Reject", disabled=not reason.strip() or f.status == "rejected"):
            store.decide(c.id, "rejected", reviewer, reason=reason.strip())
            st.rerun()
        if d.button("Reopen", disabled=f.status in ("open",)):
            store.decide(c.id, "reopened", reviewer)
            st.rerun()
        history = [x for x in store.decisions() if x["finding_id"] == c.id]
        if history:
            st.markdown("##### Decisions")
            st.dataframe(pd.DataFrame(history)[["decided_at", "reviewer", "decision", "reason"]],
                         hide_index=True, width="stretch")

    calls = store.llm_calls(c.id)
    st.markdown("##### Trace")
    if not calls:
        st.caption("No LLM call was made for this finding.")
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
        if f.status in ("open", "accepted"):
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

    st.subheader("Site-level findings")
    if not site_findings:
        st.caption("None.")
        return
    df = findings_frame(site_findings)
    event = st.dataframe(df.drop(columns=["ID", "Subject"]), hide_index=True, width="stretch",
                         on_select="rerun", selection_mode="single-row", key=f"site-table-{st.session_state.get('nonce', 0)}")
    if event.selection.rows:
        go("Finding detail", df.iloc[event.selection.rows[0]]["ID"])


def page_export() -> None:
    st.header("Export and audit trail")
    accepted = [f for f in findings if f.status == "accepted"]
    last = store.latest_decisions()
    st.subheader(f"Queries queued for export ({len(accepted)})")
    st.caption("Accepting a finding queues its query here. SiteSignal does not contact sites; the file is "
               "loaded into the EDC system by the data manager.")
    if accepted:
        out = pd.DataFrame([{
            "finding_id": f.candidate.id, "site": f.candidate.siteid, "subject": f.candidate.usubjid or "",
            "check_type": f.candidate.error_type, "records": "; ".join(f.candidate.recids[:6]),
            "query_text": f.draft_query, "approved_by": last.get(f.candidate.id, {}).get("reviewer", ""),
            "approved_at": last.get(f.candidate.id, {}).get("decided_at", ""),
        } for f in accepted])
        st.dataframe(out, hide_index=True, width="stretch")
        buf = io.StringIO()
        out.to_csv(buf, index=False)
        st.download_button("Download queries (CSV)", buf.getvalue(), "sitesignal_queries.csv", "text/csv",
                           type="primary")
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
               "open a finding to see its trace.")


{"Study setup": page_setup, "Findings queue": page_queue, "Finding detail": page_detail,
 "Site overview": page_sites, "Export and audit trail": page_export}[page]()
