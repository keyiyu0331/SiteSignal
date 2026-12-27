# LLM configuration

Status: implemented in Stage 2. The configuration lives in one file, `sitesignal/llm/client.py`; prompts are in `prompts/`, one file per step, with the version in the file name. First live runs were made on 2026-12-26 (see the README status table). Step 1 is on prompt version 2; steps 3 and 4 are version 1 and untuned. Prompt changes are recorded under "Prompt change log" below.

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
| 3. Judge, explain, draft | One candidate plus the records behind it | Finding: classification, explanation, cited record IDs and values, draft query | None |
| 4. Critic pass | One finding plus the subject's other records | Verdict (keep, downgrade, drop) with cited records | None |

Steps 2 (detection) and 3b (citation check) are code and make no LLM call.

Failure handling: if a finding fails the citation check, step 3 is retried once with the error; after a second failure the finding is shown with a rule-written explanation and marked for manual review. The critic runs once. A critic verdict that fails the citation check, or a critic call that errors twice, keeps the finding.

### Prompts and schemas

| Step | System prompt | Output schema | User message |
|---|---|---|---|
| 1 | `prompts/propose_checks_v2.md` | `Proposal` in `sitesignal/llm/propose_checks.py` | Data dictionary, then the protocol text (about 40,000 tokens, extracted from Appendix 1 of the public pilot study report) |
| 3 | `prompts/judge_v1.md` | `Judgment` in `sitesignal/schemas.py` | JSON: the check, the facts code computed, the candidate's records |
| 4 | `prompts/critic_v1.md` | `CriticVerdict` in `sitesignal/schemas.py` | JSON: the finding, its records, the subject's other records (or all site statistics) |

Step 1 returns logic from a fixed vocabulary (`value_range`, `visit_window`, `prohibited_medication`, or `not_executable`), never code. Code checks that the quoted protocol text appears in the protocol and that the logic can run; a proposal that fails either check cannot be approved without an edit.

### What the code guarantees

Each line has a test in `tests/test_pipeline.py`.

- A candidate raised by a check always ends as a stored finding, whatever the LLM returns.
- Citation check: record exists, field exists, value matches; record IDs mentioned in the explanation or query text must exist too.
- A finding the LLM judges "not an issue" or the critic drops stays in the store and is visible in the app under that status.
- A finding a reviewer rejected is not raised again and costs no LLM call.
- `--max-llm-per-type` (default 20) caps how many candidates of one check type go to the LLM, highest priority first. The rest keep rule-written text and are labelled so.

## Prompt change log

| Date | Step | Change | Why | Effect |
|---|---|---|---|---|
| 2026-12-26 | 1 | `propose_checks_v1` to `propose_checks_v2`: `value_range` needs a real column; a rule about one lab or vital-sign test (stored as test code plus value) goes to `not_executable` | First live run: v1 proposed a resting heart rate check as `VS.PULSE`. PULSE is a `VSTESTCD` value, not a column, and the run stopped in detection with a `KeyError` | With v2 the heart-rate rule is proposed as `not_executable` in both runs (month 18 seed 1, month 24 seed 2). Both runs completed: 16 of 17 found, 0 false alarms, 0 look-alikes flagged, fallback rate 0. There is no v1 score to compare with, because the v1 run did not finish |

Code change made with it: `validate_logic` now takes the snapshot's tables and refuses a `value_range` check whose table or column does not exist, so such a proposal cannot be approved or run whatever the prompt says (test in `tests/test_checks.py`).

## Changes from the Stage 1 plan

| Stage 1 plan | As built | Why |
|---|---|---|
| Unit mix-up: imperial value in a metric field | Metric value in an imperial field (weight in LB, temperature in F) | The pilot study records weight in pounds and temperature in Fahrenheit |
| Adverse events as collected | One record per event (latest collected state) | The pilot form re-collects each event at every visit, which made every event look like a duplicate |
| Four reviewer screens | Five pages: the fourth screen's export and audit trail became its own page | Clearer in Streamlit |
| Web app as in the mockup | Streamlit app | Build time; the mockup still defines what each screen shows |

## Baselines (Stage 3, not built)

| Arm | Prompt | Tools |
|---|---|---|
| A. LLM alone | One prompt: protocol, data as CSV, the output schema | None |
| B. LLM with code tool | Same prompt as A | Anthropic server-side code execution (`code_execution_20260521`) with the data files |
| C. Engineered LLM agent | B plus a monitoring playbook: data dictionary, error categories, site statistics to compute | Same as B |

## Logging

Every LLM call stores the model ID, effort, prompt version, system prompt, full input, full output, token counts, time, and any error (table `llm_calls`). The finding detail page shows the calls made for that finding.
