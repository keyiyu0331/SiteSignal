# LLM configuration

Status: implemented in Stage 2. The configuration lives in one file, `sitesignal/llm/client.py`; prompts are in `prompts/`, one file per step, with the version in the file name. First live runs were made on 2026-12-26 (see the README status table). Step 1 is on prompt version 2. Steps 3 and 4 are on version 2, written for groups of flags, and were run live on 2026-12-27. Prompt changes are recorded under "Prompt change log" below.

## Model

| Item | Value |
|---|---|
| Model | Claude Opus 5.5 |
| Model ID | `claude-opus-5-5` |
| Provider | Anthropic API (first-party) |
| Thinking | Adaptive (`thinking: {type: "adaptive"}`) |
| Effort | `high` (`output_config.effort`), fixed for every call and every arm |
| Sampling | Not configurable. This model does not accept `temperature`, `top_p`, or `top_k`, so repeatability is measured (run-to-run agreement over 3 runs), not set. |
| Output | Schema-constrained structured output (`output_config.format`) |
| Max output tokens | 16,000 per call, streamed |
| Fallback model | None. Server-side refusal fallbacks are left off on purpose: a silent switch to another model would break the same-model comparison. A refused call counts as a failed call and follows the failure handling below. |
| Fine-tuning | None |
| Retrieval (RAG) | None. The protocol fits in context, and data is passed as the specific records behind each candidate. |

The same model and settings are used in SiteSignal and in every baseline, so that differences come from the design and not from the model.

## LLM steps in SiteSignal

| Step | Input | Output | Tools |
|---|---|---|---|
| 1. Propose study checks | Protocol text | List of checks: rule, quoted protocol source, structured logic, open questions | None |
| 3. Judge, explain, draft | One group of flags plus the records behind them | For each flag: ask, record (visit dates only) or dismiss. For the group: explanation, cited record IDs and values, one draft query | None |
| 4. Critic pass | The "ask" flags of a group plus the subject's other records | One verdict per flag (keep, downgrade, drop) with cited records | None |
| 4b. Redraft, only when flags leave a group | The remaining flags and their records | One query, with citations | None |

Steps 2 (detection), 2b (grouping) and 3b (citation check) are code and make no LLM call.

Failure handling: if an answer fails the citation check, or does not give each flag exactly one allowed answer, step 3 is retried once with the problems listed; after a second failure the group is shown with rule-written text and marked for manual review. The critic runs once per group. A critic verdict that fails the citation check, or a critic call that errors twice, keeps the flag.

### Prompts and schemas

| Step | System prompt | Output schema | User message |
|---|---|---|---|
| 1 | `prompts/propose_checks_v2.md` | `Proposal` in `sitesignal/llm/propose_checks.py` | Data dictionary, then the protocol text (about 40,000 tokens, extracted from Appendix 1 of the public pilot study report) |
| 3 | `prompts/judge_v2.md` | `GroupJudgment` in `sitesignal/schemas.py` | JSON: the flags with their rule and the facts code computed, their records, earlier decisions on the same patient |
| 4 | `prompts/critic_v2.md` | `GroupCritique` in `sitesignal/schemas.py` | JSON: the "ask" flags, their records, the subject's other records (or all site statistics) |
| 4b | `prompts/redraft_v1.md` | `QueryDraft` in `sitesignal/schemas.py` | JSON: the remaining flags and their records |

Step 1 returns logic from a fixed vocabulary (`value_range`, `visit_window`, `prohibited_medication`, or `not_executable`), never code. Code checks that the quoted protocol text appears in the protocol and that the logic can run; a proposal whose logic cannot run cannot be approved without an edit. A proposal whose quote is not found is shown with a red warning; a person can still approve it in the app, and the scripted reviewer used for test runs does not.

### What the code guarantees

Tests are in `tests/`; the name is given for each line.

- A flag raised by a check is always stored, in exactly one group, whatever the LLM returns (`test_every_call_failing_still_stores_every_flag_for_manual_review`, `test_every_undecided_flag_is_in_exactly_one_group`).
- Citation check: record exists, field exists, value matches; record IDs mentioned in the explanation or query text must exist too (`test_citation_check_catches_wrong_value_missing_record_and_invented_id_in_text`).
- A flag the LLM dismisses or the critic drops stays visible and still needs a person's decision (`test_progress_does_not_count_llm_dismissals`).
- Only visit dates can be closed in bulk (`test_safety_types_never_reach_a_bulk_line`).
- A visit outside its window cannot be dismissed by the LLM: code reads "dismiss" as "record", also in results saved earlier (`test_a_dismissed_late_visit_is_recorded_not_dismissed`, `test_a_saved_dismissal_of_a_late_visit_is_read_as_record`).
- A visit whose question the critic dropped can be recorded in bulk only if code confirmed the critic's citation; the list shows the critic's reason (`test_a_visit_the_critic_dropped_joins_the_nothing_to_ask_line`, `test_a_drop_the_citation_check_refused_keeps_the_group_out`, `test_list_reason_names_the_second_review_for_a_dropped_visit`). No other check type is affected (`test_a_dropped_flag_of_another_type_is_never_bulk`).
- A medication is flagged as prohibited only when its name matches a listed name up to a misspelling, and not when it is applied to the skin (`test_r6_silent_for_names_that_only_look_alike`, `test_r6_skips_medication_applied_to_the_skin`).
- A query is sent only for the flags it was written for, unless its text is changed (`test_unticking_blocks_sending_until_the_text_changes`).
- A query never covers more than one patient (`test_query_cannot_cover_the_study_wide_group`).
- A flag a reviewer decided is not raised again and costs no LLM call (`test_rejected_finding_is_not_raised_again_and_costs_no_llm_call`).
- An unchanged group is not paid for twice, also after an interrupted run (`test_undecided_group_is_not_paid_for_twice`, `test_interrupted_run_keeps_paid_results`).
- There is no limit per check type. `--max-llm-groups` sets an overall limit for testing; groups beyond it are labelled "Not reviewed by the LLM" (`test_overall_limit_marks_the_rest_not_reviewed`).

## Prompt change log

| Date | Step | Change | Why | Effect |
|---|---|---|---|---|
| 2026-12-26 | 1 | `propose_checks_v1` to `propose_checks_v2`: `value_range` needs a real column; a rule about one lab or vital-sign test (stored as test code plus value) goes to `not_executable` | First live run: v1 proposed a resting heart rate check as `VS.PULSE`. PULSE is a `VSTESTCD` value, not a column, and the run stopped in detection with a `KeyError` | With v2 the heart-rate rule is proposed as `not_executable` in both runs (month 18 seed 1, month 24 seed 2). Both runs completed: 16 of 17 found, 0 false alarms, 0 look-alikes flagged, fallback rate 0. There is no v1 score to compare with, because the v1 run did not finish |
| 2026-12-27 | 3, 4 | `judge_v1` to `judge_v2` and `critic_v1` to `critic_v2`: one call covers a group of flags; each flag gets ask, record or dismiss; an ordinary late visit is "record". New `redraft_v1` | With 20 candidates per check type, 377 of 472 flags in the first live run were never read. Grouping lets the LLM read every group and see one patient's flags together | Live runs on month 18 seed 1 and month 24 seed 2: 16 of 17 found, 0 false alarms, 0 look-alikes flagged in both, the same as before grouping. Fallback rate 0 and 0.002, no unconfirmed citations, no failed calls. 321 of 322 and 403 of 404 groups read by the LLM; 283 and 356 groups left to open, 154 and 158 queries drafted, no planted visit error recorded in bulk. Cost about $20 and $23 (546 and 671 calls), against about $5 and $6 before. Step 1 ran again with a different set of checks, so flag counts are not comparable one to one |

Code changes after the live comparison (2026-12-27; no prompt changed; rerun live the same day): stricter name match and no topical medication in the prohibited-medication check, flag text that says the rule also holds during the study, and "dismiss" read as "record" for visit dates. The reasons and the numbers are in the README. Effect on the live rerun (month 18 seed 1, month 24 seed 2): medication flags 451 to 125 and 450 to 52, groups to open 283 to 185 and 356 to 204, still 16 of 17 found, 0 false alarms, 0 look-alikes flagged, fallback rate 0; 66 and 38 groups re-read, about $4.80 and $2.65. Groups whose flags or flag text changed are sent to the LLM again; the others are reused from the saved results.

Code change made with the first entry: `validate_logic` now takes the snapshot's tables and refuses a `value_range` check whose table or column does not exist, so such a proposal cannot be approved or run whatever the prompt says (test in `tests/test_checks.py`).

## Changes from the Stage 1 plan

| Stage 1 plan | As built | Why |
|---|---|---|
| Unit mix-up: imperial value in a metric field | Metric value in an imperial field (weight in LB, temperature in F) | The pilot study records weight in pounds and temperature in Fahrenheit |
| Adverse events as collected | One record per event (latest collected state) | The pilot form re-collects each event at every visit, which made every event look like a duplicate |
| Four reviewer screens | Six pages: export and audit trail became its own page, and bulk lines have a review list | Clearer in Streamlit |
| Findings reviewed one by one | Flags reviewed in groups; small visit deviations recorded in bulk | A month 18 run raises over 350 flags, too many to read singly |
| Web app as in the mockup | Streamlit app | Build time; the mockup still defines what each screen shows |

## Baselines (Stage 3, not built)

| Arm | Prompt | Tools |
|---|---|---|
| A. LLM alone | One prompt: protocol, data as CSV, the output schema | None |
| B. LLM with code tool | Same prompt as A | Anthropic server-side code execution (`code_execution_20260521`) with the data files |
| C. Engineered LLM agent | B plus a monitoring playbook: data dictionary, error categories, site statistics to compute | Same as B |

## Logging

Every LLM call stores the model ID, effort, prompt version, system prompt, full input, full output, token counts, time, and any error (table `llm_calls`). The group page shows the calls made for that group.
