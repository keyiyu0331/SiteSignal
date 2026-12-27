# Group Flags Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Review flags in groups, so every flag ends with a decision and the 20-per-type LLM limit goes away.

**Architecture:** Checks still produce one `Candidate` per flag, and `Finding` stays per flag so scoring stays per flag. A new `Group` holds what is shared: explanation, citations, query. `grouping.py` forms groups, `pipeline.py` runs the LLM per group, and `review.py` holds every reviewer action and rule so the app only draws.

**Tech Stack:** Python 3.13, pandas, pydantic, scipy, SQLite, Streamlit 1.69, pytest.

**Spec:** `docs/superpowers/specs/2026-12-27-group-flags-design.md`

## Global Constraints

- Detection, grouping and record lists come from code. The LLM never picks records, forms groups or changes data.
- Model `claude-opus-5-5`, effort `high`, unchanged. No new dependency.
- "record" is allowed for R4 flags only. Only R4 flags can ever be closed in bulk.
- A query never covers more than one patient.
- A flag is never lost: any LLM failure still stores the flag, undecided.
- The LLM dismissing a flag, or the critic dropping it, is not a decision.
- A prompt change is a new version file; old files stay. No live API call in any test.
- Run tests with `python -m pytest -q`. End commits with the session's attribution lines.
- Tasks 4 to 8 leave the app or scoring broken in between. **Do not push until Task 8 passes.**

## Review Focus

1. The run stops halfway (closed laptop, lost network): paid results are kept, and the next run calls the LLM only for the rest. Pinned in Task 4.
2. Every LLM call fails (bad key): the run finishes, every group is marked for manual review, and nothing appears under "LLM found nothing to ask". Pinned in Task 4.
3. "Record all" is pressed on an outdated page: only flags that are still undecided and still eligible are recorded. Pinned in Task 6.
4. Month 12, then 18, then 24: a month 12 decision still holds at month 24. Pinned in Task 7.
5. A flag decided in an earlier run is reopened after its group is gone: it gets a group and can be decided. Pinned in Task 6.

## File Structure

| File | Responsibility |
|---|---|
| `sitesignal/schemas.py` | Add `Group`, LLM output types; slim `Finding` |
| `sitesignal/grouping.py` (new) | Flags in, groups out. Pure code |
| `sitesignal/store.py` | Groups, saved LLM results, separated flags, version check |
| `sitesignal/llm/judge.py`, `critic.py` | Per-group inputs, answer validation, redraft |
| `prompts/judge_v2.md`, `critic_v2.md`, `redraft_v1.md` (new) | Prompts |
| `sitesignal/pipeline.py` | Run groups through the LLM, reuse saved results |
| `sitesignal/checks/site.py`, `registry.py` | Site visit pattern, type `S6` |
| `sitesignal/review.py` (new) | Bulk lines, reviewer actions, exports |
| `sitesignal/workspace.py`, `scripts/run_pipeline.py`, `eval/score.py` | Wiring, cost preview, scoring |
| `app/streamlit_app.py` | Queue of groups, group page, exports |

---

### Task 1: Form the groups

**Files:** Modify `sitesignal/schemas.py`; create `sitesignal/grouping.py`; test `tests/test_grouping.py`.

**Interfaces — Produces:**

```python
class Group(BaseModel):
    id: str                         # "G-" + first 10 hex of sha1(kind + "|" + sorted flag ids)
    kind: Literal["small_deviations", "patient", "odd_one_out", "separated", "site"]
    error_type: str
    usubjid: str | None = None      # None for small_deviations and site
    siteid: str = ""                # "" for small_deviations
    flag_ids: list[str]             # highest priority first
    priority: float                 # highest of its flags
    explanation: str = ""
    citations: list[Citation] = []
    draft_query: str = ""
    query_covers: list[str] = []    # flag ids the current draft_query is about
    explained_by: Literal["llm", "rule"] = "rule"
    manual_review: bool = False
    citation_errors: list[str] = []
    not_reviewed: bool = False      # left out by the overall limit

SMALL_DAYS = 2; ODD_DAYS = 10; ODD_MIN_FLAGS = 3        # in grouping.py
def build_groups(candidates: list[Candidate], decided: set[str], separated: set[str]) -> list[Group]
def make_group(kind: str, candidates: list[Candidate]) -> Group   # also fills rule-written text
```

`candidates` is every flag, decided ones included, because rules 2 and 3 need them. Returned groups hold undecided flags only, sorted by priority, highest first. Separated flags form one `separated` group per patient and check type, before rules 2 to 4 are applied. Rule-written text: `explanation` joins the flag summaries with newlines; `draft_query` is `"For subject {usubjid}: {summaries} Please review the attached records and confirm or correct the data."` (site groups: `"For site {siteid}: ..."`; small deviations: empty); `query_covers` is all `flag_ids`.

- [ ] **Step 1: Write the failing tests.** Helper `r4(u, outside, dev)` builds an R4 `Candidate` with `facts={"days_outside_window": outside, "days_from_planned": dev}`.

```python
def test_patient_with_only_small_deviations_goes_to_the_study_wide_group():
    g = build_groups([r4("A", 2, 5), r4("B", 1, 4)], set(), set())
    assert [(x.kind, len(x.flag_ids)) for x in g] == [("small_deviations", 2)]

def test_mixed_patient_keeps_small_deviations_in_the_patient_group():
    g = build_groups([r4("A", 2, 5), r4("A", 4, 7)], set(), set())
    assert [(x.kind, len(x.flag_ids)) for x in g] == [("patient", 2)]

def test_decided_large_deviation_still_keeps_the_small_one_out_of_bulk():
    small, big = r4("A", 2, 5), r4("A", 4, 7)
    g = build_groups([small, big], {big.id}, set())
    assert [(x.kind, x.flag_ids) for x in g] == [("patient", [small.id])]

def test_odd_one_out_stands_alone():
    # 01-705-1393: 7,6,8,6,6 days, then 27
    g = build_groups([r4("A", d - 4, d) for d in (7, 6, 8, 6, 6, 27)], set(), set())
    assert sorted((x.kind, len(x.flag_ids)) for x in g) == [("odd_one_out", 1), ("patient", 5)]

def test_exactly_ten_days_apart_or_only_two_flags_is_not_odd():
    assert len(build_groups([r4("A", 3, 7), r4("A", 3, 7), r4("A", 13, 17)], set(), set())) == 1
    assert len(build_groups([r4("A", 3, 7), r4("A", 30, 34)], set(), set())) == 1

def test_other_types_group_per_patient_and_type_and_site_flags_stand_alone(): ...
    # two R7 of A + one R6 of A + S1 site 701 + S2 site 701 -> 4 groups
def test_separated_flag_leaves_bulk_and_same_input_gives_same_ids(): ...
    # separated small flag -> kind "separated"; ids equal when candidates are given in reverse order
def test_every_undecided_flag_is_in_exactly_one_group(): ...
    # union of flag_ids over a mixed list == undecided ids, no duplicates
```

- [ ] **Step 2:** `python -m pytest tests/test_grouping.py -q`. Expected: import error.
- [ ] **Step 3:** Implement the interface above.
- [ ] **Step 4:** Same command. Expected: 8 passed.
- [ ] **Step 5:** Commit: `Group flags by patient, small deviations and odd ones out`.

---

### Task 2: Store groups, saved results and separated flags

**Files:** Modify `sitesignal/store.py`; test `tests/test_store.py`.

**Interfaces — Consumes:** `Group`. **Produces on `Store`:**

```python
class OldRunError(RuntimeError): ...    # raised by Store(path) for a database from before this change
save_group(g) / groups() -> list[Group] / group(id) -> Group | None / delete_group(id)
save_result(key: str, body: dict) / result(key: str) -> dict | None
separate(flag_ids: list[str], reviewer: str) / separated() -> set[str]
decide(finding_id, decision, reviewer, reason="", query_text="", query_id="", method="individual")
import_decisions(previous: Store) -> None
```

- Version: `PRAGMA user_version = 2` on a new file. Existing tables with a lower version raise `OldRunError` before anything is written.
- New `decisions` columns: `query_id TEXT`, `method TEXT`, `carried INTEGER DEFAULT 0`. `method` is `individual`, `bulk: small deviations` or `bulk: nothing to ask`.
- `decision` adds `recorded`. `decide` raises `ValueError` for `recorded` on a finding that is not R4.
- `import_decisions` copies the previous store's latest decisions with `carried=1`, and its separated flags, skipping any flag that already has a decision row here. Repeating it adds nothing.
- `clear_findings` also clears groups. It never touches results, decisions or separated flags.
- In this task `decide` keeps accepting its old arguments, so existing tests stay green.

- [ ] **Step 1: Write the failing tests:** `test_group_round_trip`; `test_old_database_is_refused_and_left_unchanged` (create the old tables with `sqlite3`, compare file bytes before and after); `test_results_survive_clear_findings`; `test_recorded_is_refused_for_a_non_visit_flag`; `test_import_carries_decisions_and_separations_once` (import twice, one row with `carried == 1`); `test_import_does_not_override_a_reopened_flag`.
- [ ] **Step 2:** `python -m pytest tests/test_store.py -q`. Expected: failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `python -m pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit: `Store groups, saved LLM results and separated flags`.

---

### Task 3: Judge, critique and redraft a whole group

**Files:** Modify `sitesignal/schemas.py`, `sitesignal/llm/judge.py`, `sitesignal/llm/critic.py`; create the three prompts; test `tests/test_group_llm.py`.

**Interfaces — Produces:**

```python
class FlagAnswer(BaseModel):    flag: str; answer: Literal["ask", "record", "dismiss"]
class GroupJudgment(BaseModel): answers: list[FlagAnswer]; explanation: str; citations: list[Citation]; draft_query: str
class FlagVerdict(BaseModel):   flag: str; verdict: Literal["keep", "downgrade", "drop"]; reason: str; citations: list[Citation]
class GroupCritique(BaseModel): verdicts: list[FlagVerdict]
class QueryDraft(BaseModel):    draft_query: str; citations: list[Citation]

# judge.py
def build_group_input(snap, group, cands: dict[str, Candidate], checks: dict[str, Check], decided: list[dict], previous_errors=None) -> str
def judge_group(llm, snap, group, cands, checks, decided, previous_errors=None) -> GroupJudgment
def answer_problems(group: Group, j: GroupJudgment) -> list[str]
def redraft(llm, snap, group, cands, checks, flag_ids: list[str], previous_errors=None) -> QueryDraft
# critic.py
def build_group_input(snap, group, cands, ask_ids: list[str]) -> str
def critique_group(llm, snap, group, cands, ask_ids) -> GroupCritique
```

The LLM sees flags as `F1`, `F2`, ... in `group.flag_ids` order (same labels in all three steps); code maps them back. Judge input: `check_type`, `level`, `subject`, `site`, `snapshot_date`, `flags` (label, rule, protocol_quote, rule_summary, facts, record_ids), `records` and `context_records` without repeats, `earlier_decisions` (summary and decision of this patient's decided flags of the same type). Step names logged: `judge`, `critic`, `redraft`; `ref` is the group id. The critic receives only the "ask" flags plus the wider records it gets today.

`answer_problems` reports: a flag with no answer, two answers, or an unknown label; "record" on a non-R4 group; an "ask" with an empty query.

Prompts keep all rules of `judge_v1` and `critic_v1` not listed here (citations, neutral query, simulated data, refutation rules). Changes in `judge_v2`: the three answers replace the three classes; doubt means "ask"; one query for all "ask" flags, naming the subject and each visit or record in words, never the labels; empty query if none. It contains this text exactly:

> For a visit date outside its window, answer "ask" only when something suggests an error in the data: the date looks mistyped, the visit is far from the patient's usual pattern, or all visits are shifted by a similar amount. An ordinary late or early visit, such as one visit 6 days late with nothing else unusual, is "record": it is a real deviation, and there is nothing to ask.

`critic_v2`: one verdict per flag received; a "drop" needs its own citation. `redraft_v1`: write one query covering only the listed flags, same query and citation rules.

- [ ] **Step 1: Write the failing tests:** `test_input_has_labels_facts_and_no_repeated_records` (two R4 flags sharing one Baseline record, which appears once); `test_answer_problems` (one assertion per problem above, and `[]` for a valid answer); `test_critic_input_has_only_ask_flags_and_no_other_patient`; `test_redraft_input_lists_only_the_given_flags`; `test_judge_v2_contains_the_visit_rule` (the quoted text, whitespace normalised).
- [ ] **Step 2:** `python -m pytest tests/test_group_llm.py -q`. Expected: failures.
- [ ] **Step 3:** Implement, and write the prompts. Leave the old functions in place.
- [ ] **Step 4:** `python -m pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit: `Judge, critique and redraft a whole group`.

---

### Task 4: Run the pipeline on groups

**Files:** Modify `sitesignal/pipeline.py`, `sitesignal/schemas.py`; remove the per-flag functions from `judge.py` and `critic.py`; rewrite `tests/test_pipeline.py`.

**Interfaces — Produces:**

```python
class Finding(BaseModel):      # one flag
    candidate: Candidate
    group_id: str = ""
    answer: Literal["ask", "record", "dismiss"] | None = None    # None: no LLM answer
    explained_by, manual_review, citation_errors, critic_verdict, critic_reason, critic_citations   # as now
    status: Literal["open", "not_issue", "dropped_by_critic", "accepted", "recorded", "rejected", "suppressed"]
DECIDED = {"accepted", "recorded", "rejected", "suppressed"}     # schemas.py

def run(snap, checks, store, llm=None, *, use_critic=True, max_llm_groups=None, workers=8, progress=...) -> list[Finding]
def process_group(llm, snap, group, findings, checks, decided, store, use_critic=True) -> tuple[Group, list[Finding]]
def redraft_query(llm, snap, group, findings, checks, flag_ids) -> Group
def result_key(snap, group, findings, checks, decided, use_critic) -> str
```

Rules the tests pin:
- Removed: `Judgment`, `CriticVerdict`, `max_llm_per_type`, `previous_decisions`, and `classification`, `explanation`, `citations`, `draft_query` on `Finding`.
- `answer_problems` and `check_citations` problems together count as one failed attempt. Two failures: rule-written text, `manual_review=True` on the group and its flags, `answer=None`, status `open`.
- Status: ask and record are `open`; dismiss is `not_issue`.
- The critic runs once per group and only with an "ask". A missing or repeated verdict for a flag means keep. A "drop" or "downgrade" with bad citations is `rejected` for that flag only.
- If the critic drops some "ask" flags, `redraft_query` runs for the rest (at most two attempts, then the rule-written query for those flags and `manual_review=True`). If it drops all, the query is empty.
- `query_covers` always equals the flags `draft_query` is about.
- `result_key` is a sha256 of the judge input, the critic's wider records, the three prompt names and their text, model, effort and `use_critic`. A result is saved as soon as its group finishes, and only if it is LLM-written, not manual review, and no critic call failed.
- `max_llm_groups` counts groups that need a call, highest priority first; the rest get `not_reviewed=True`.
- Decided flags are not grouped. Their stored `Finding` is kept with its status (`suppressed` for rejected, as now).

- [ ] **Step 1: Write the failing tests.** Port every existing test in `tests/test_pipeline.py` to the new types except `test_llm_cap_per_type`; keep the step 1 tests as they are. Add:

```python
test_visit_group_gets_one_judge_call_for_all_its_flags
test_bad_answer_set_is_retried_once_then_falls_back
test_critic_drops_one_of_two_flags_and_the_query_is_redrafted
    # calls == ["judge", "critic", "redraft"]; query_covers == [the kept flag]
test_all_ask_flags_dropped_leaves_no_query
test_no_critic_call_when_nothing_is_asked
test_undecided_group_is_not_paid_for_twice          # second run: llm.calls == []
test_changed_record_is_judged_again
test_interrupted_run_keeps_paid_results
    # 2 groups, workers=1, second judge raises KeyboardInterrupt; the rerun makes calls for 1 group only
test_every_call_failing_still_stores_every_flag_for_manual_review
test_overall_limit_marks_the_rest_not_reviewed
test_same_visit_flagged_by_two_window_checks_is_one_flag
```

- [ ] **Step 2:** `python -m pytest tests/test_pipeline.py -q`. Expected: failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `python -m pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit: `Run the LLM steps once per group`.

---

### Task 5: Site visit pattern

**Files:** Modify `sitesignal/schemas.py` (`ERROR_TYPES["S6"] = "Site: visits out of window"`), `sitesignal/checks/site.py`, `sitesignal/checks/registry.py`; test `tests/test_checks.py`, `tests/test_pilot_case.py`.

**Interfaces — Produces:** `site.visit_pattern(snap, checks: list[Check], r4: list[Candidate], check: Check) -> list[Candidate]`; built-in check `SITE-S6`, called by `run_checks` after all other checks because it needs their R4 flags.

Values: `S6_min_patients` 5, `S6_min_ratio` 1.5, `S6_max_p` 0.001, one-sided `scipy.stats.fisher_exact`. Denominator: rows of SV whose visit has a window in an approved R4 check and whose patient has the anchor visit. Write these SITESTAT columns so they can be cited: `VISITS_CHECKED`, `VISITS_OUT_OF_WINDOW`, `VISITS_OUT_OF_WINDOW_SHARE`, `VISITS_OUT_OF_WINDOW_SHARE_OTHER_SITES`, `SUBJECTS_OUT_OF_WINDOW`, `VISITS_OUT_OF_WINDOW_P`.

- [ ] **Step 1: Write the failing tests:** `test_site_visit_pattern_thresholds` (synthetic SV: flagged; not flagged with 4 patients); `test_site_visit_pattern_without_visit_flags_or_checks` (returns `[]`, no division error); `test_site_pattern_on_the_pilot`, following how `test_pilot_case.py` builds or skips its cases: month 18 seed 1 gives `{"716"}`, month 24 seed 2 gives `{"705", "708", "714", "716"}`.
- [ ] **Step 2:** `python -m pytest tests/test_checks.py tests/test_pilot_case.py -q`. Expected: failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `python -m pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit: `Flag sites where visits outside the window cluster`.

---

### Task 6: Reviewer actions

**Files:** Create `sitesignal/review.py`; test `tests/test_review.py`.

**Interfaces — Produces:**

```python
LINES = {"small": "Small visit deviations", "nothing_to_ask": "LLM found nothing to ask"}
def bulk_line(group, findings: list[Finding]) -> str | None         # "small", "nothing_to_ask" or None
def progress(store) -> tuple[int, int]                              # decided, total
def can_send(group, text: str, ticked: list[str]) -> bool
def send_query(store, group_id, flag_ids, text, reviewer) -> str    # returns the query id
def record(store, group_id, flag_ids, reviewer) -> None
def close(store, group_id, flag_ids, reason, reviewer) -> None
def record_line(store, line: str, reviewer) -> int                  # flags recorded
def separate(store, flag_ids, reviewer) -> list[Group]
def reopen(store, flag_id, reviewer) -> None
def query_rows(store) -> list[dict]; def deviation_rows(store, snap) -> list[dict]
```

Rules:
- `nothing_to_ask` needs: kind `patient`, type R4, `explained_by == "llm"`, not manual review, and answer `record` on **every** flag of the group, decided ones included.
- `record_line` works out its members from the store at that moment, not from the page.
- `can_send`: text is not blank, at least one flag is ticked, and either the text differs from `group.draft_query` or the ticked set equals `query_covers`.
- Every action raises `ValueError` if a flag is outside the group or already decided. `send_query` also refuses `small_deviations`. `close` needs a reason.
- `send_query` makes one `query_id` (`"Q-"` + 8 hex) shared by all its flags.
- `separate` moves flags out of their group (deleting it when empty) into one `separated` group per patient, keeping the old explanation if the LLM wrote it. A separated group never enters a bulk line, even if the LLM later answers "record".
- `reopen` sets the flag back to `open`; if its group no longer exists, it makes a new one with rule-written text.
- Exports list decisions made in this run database only (`carried = 0`), so an earlier query is not sent twice. Query columns: `query_id, site, subject, check_type, records, query_text, approved_by, approved_at`. `records` is every record of every flag. Deviation columns: `flag_id, site, subject, visit, actual_date, planned_date, days_from_planned, window_days, method, approved_by, approved_at`.

- [ ] **Step 1: Write the failing tests:**

```python
test_nothing_to_ask_excludes_ask_dismiss_odd_manual_review_separated_and_rule_text   # parametrized
test_safety_types_never_reach_a_bulk_line            # R2, R3, R5, R6, R7, P1
test_record_line_skips_flags_decided_since_the_page_was_drawn
test_unticking_blocks_sending_until_the_text_changes
test_one_query_id_and_every_record_listed
test_query_cannot_cover_the_study_wide_group
test_close_needs_a_reason_and_record_refuses_non_visit_flags
test_separated_flag_is_queryable_and_stays_separate_after_a_rerun
test_reopen_after_the_group_is_gone
test_progress_does_not_count_llm_dismissals
test_exports_leave_out_carried_decisions
```

- [ ] **Step 2:** `python -m pytest tests/test_review.py -q`. Expected: failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Same command. Expected: all pass.
- [ ] **Step 5:** Commit: `Add reviewer actions for groups and bulk lines`.

---

### Task 7: Workspace, command line and scoring

**Files:** Modify `sitesignal/workspace.py`, `scripts/run_pipeline.py`, `eval/score.py`; test `tests/test_workspace.py`, `tests/test_score.py`.

**Interfaces — Produces:**

```python
def default_run_dir(snapshot_dir: Path) -> Path       # runs/<name>, or runs/<name>-v2 if runs/<name> is an old run
class Preview(NamedTuple): flags: int; groups: int; llm_groups: int; dollars: float
Workspace.old_run_dir: Path | None
Workspace.preview(use_critic=True) -> Preview          # detection and grouping only, no LLM call
Workspace.run(llm, previous=None, **kw)                # imports previous decisions first
Workspace.redraft(llm, group_id, flag_ids) -> Group; Workspace.ask_llm(llm, group_id) -> Group
```

- `dollars`: characters of judge input, critic input and prompts divided by 3.5, at $4 per million tokens, plus 1,000 output tokens per call at $20 per million. Groups with a saved result cost nothing. Always shown as "about".
- Command line: `--max-llm-per-type` is replaced by `--max-llm-groups` (default 0, meaning all). It prints the preview before the run, and groups and flags after it. An old `--previous` directory stops with a one-line message.
- Scoring reads `default_run_dir`. `REPORTED = {"open", "accepted", "recorded"}`. Skip `S6` entirely. Citations are checked per group. `fallback_rate` is manual-review groups over groups sent to the LLM. Remove `judged_not_issue`; add `flags_dismissed`, `groups_total`, `groups_to_open` (groups in no bulk line, not decided), `queries_drafted`, `planted_visit_errors_recorded` (injected R4 whose flag has answer `record`).

- [ ] **Step 1: Write the failing tests:** `test_old_run_is_left_alone_and_a_new_folder_is_used`; `test_preview_counts_groups_and_makes_no_call`; `test_preview_is_free_after_a_run`; `test_month_12_decision_holds_at_month_24` (three workspaces in a chain); `test_ask_llm_updates_a_separated_group`; and for scoring on a tiny case written to `tmp_path`: `test_recorded_planted_visit_counts_as_found_and_is_reported_separately`, `test_site_pattern_is_not_scored`.
- [ ] **Step 2:** `python -m pytest tests/test_workspace.py tests/test_score.py -q`. Expected: failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `python -m pytest -q`, then for `m12_s1`, `m18_s1`, `m24_s2` in parallel run `run_pipeline.py --no-llm` and `eval.score` into a scratch `--run-dir`. Expected: found 17/17, 16/17, 16/17, with 1 false alarm each, as in the README. Groups before `S6` flags: 106, 169, 227; with them 107, 170, 231.
- [ ] **Step 5:** Commit: `Wire groups into the command line, cost preview and scoring`.

---

### Task 8: The app

**Files:** Modify `app/streamlit_app.py`; test `tests/test_app.py` (`streamlit.testing.v1.AppTest`, tiny study saved to `tmp_path`, `SITESIGNAL_SNAPSHOTS` set, working directory changed to `tmp_path`, no key).

**Consumes:** `review.py`, `Workspace.preview`, `redraft`, `ask_llm`, `old_run_dir`. Rules stay in `review.py`; the app only calls it.

- **Study setup:** the per-type number box goes. Next to Run: "N flags in N groups. N groups go to the LLM, about $X." An "Overall limit (testing)" number box, default 0 = no limit. If `old_run_dir` is set: "Results in `<dir>` were made by an earlier version and are not shown. Run the checks again; the old files are kept."
- **Review queue** (replaces Findings queue): "N of N flags decided" with a progress bar; the two bulk lines with **Record all** and **Review list**; then the table of remaining groups, highest priority first, opened by selecting a row. Columns: subject or site, check type, flags, suggestion ("Ask the site: 1 query", "Nothing to ask", "LLM suggests dismissing", "Manual review", "Not reviewed by the LLM", "Rule-written"), kind. Filters: open or decided, check type, site, text. "Decided" lists flags with a **Reopen** button.
- **Review list:** every flag of the line, by patient, with the LLM's reason where there is one, tick boxes, and **Review separately**.
- **Group page** (replaces Finding detail): flag table with tick box, answer and critic result ("ask" flags ticked at first; all ticked if there are no answers); explanation; evidence; editable query; **Send query**, **Record as deviation** (R4 only), **Close, no action** (needs a reason); **Redraft** and **Ask the LLM** (disabled without a key); trace. The help text of Send query keeps: "Queues the query for export to the EDC system. Nothing is sent to the site."
- **Export:** queries and deviation log, each with a CSV download. Decisions and usage stay.
- **Site overview:** keep, showing `S6`; opening a signal goes to its group.

- [ ] **Step 1: Write the failing tests:** `test_every_page_opens_before_and_after_a_run`; `test_run_then_record_all_moves_the_counter`; `test_send_is_disabled_after_unticking`; `test_send_query_appears_in_the_export`; `test_old_run_message_is_shown`. Each asserts `not at.exception`.
- [ ] **Step 2:** `python -m pytest tests/test_app.py -q`. Expected: failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `python -m pytest -q`. Expected: all pass. Then in a real browser (Playwright) on `m18_s1` without a key: run, Record all, open a group, untick, edit, send, export. Look at a screenshot of the queue and the group page. Expected: no exception, and counts match the store.
- [ ] **Step 5:** Commit: `Review groups instead of single flags in the app`. Pushing is allowed from here.

---

### Task 9: Documents and the live comparison

**Files:** Modify `README.md`, `docs/llm_configuration.md`, `docs/next_steps.md`, `docs/open_questions.md`; new `docs/screenshots/` for changed pages.

- [ ] **Step 1:** Update the README workflow, file table and commands; the prompt table, guarantees (one test name each) and change log in `llm_configuration.md` with effect "not measured yet"; replace screenshots. `grep -rn "max-llm-per-type\|Finding detail\|Findings queue" README.md docs --include=*.md --exclude-dir=superpowers` returns nothing. Keep the first live results, labelled "before grouping".
- [ ] **Step 2:** Add to `open_questions.md` for the CTO: is 2 days the right limit for closing in bulk; may a monitor bulk-approve deviations the LLM read; should the reason for an ordinary late visit be collected.
- [ ] **Step 3:** Write the live-run steps in `next_steps.md` for month 18 seed 1 and month 24 seed 2. Step 1 runs again, so its protocol checks can differ from the first live run; say so next to the comparison. Pass marks: found at least 16 of 17, 0 false alarms. Also record look-alikes flagged, fallback rate, `queries_drafted`, `groups_to_open`, `planted_visit_errors_recorded` and cost.
- [ ] **Step 4:** `python -m pytest -q`. Expected: all pass. Commit `Document group review` and push.
- [ ] **Step 5 (author's computer, needs the key):** Run the comparison, fill in the README and the change log. **The work is not finished until this passes.** If a pass mark is missed, tune the prompts as a new version on seeds 1 to 9 only.
