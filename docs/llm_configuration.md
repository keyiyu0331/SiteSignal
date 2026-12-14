# LLM configuration

Status: planned configuration for Stage 1. Prompts will be added under `prompts/` and versioned when the pipeline is built; any change from this document will be recorded here.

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

## Baselines

| Arm | Prompt | Tools |
|---|---|---|
| A. LLM alone | One prompt: protocol, data as CSV, the output schema | None |
| B. LLM with code tool | Same prompt as A | Anthropic server-side code execution (`code_execution_20260521`) with the data files |
| C. Engineered LLM agent | B plus a monitoring playbook: data dictionary, error categories, site statistics to compute | Same as B |

## Logging

Every LLM call stores the model ID, prompt version, full input, full output, token counts, and time. Findings shown to a reviewer link back to these records.
