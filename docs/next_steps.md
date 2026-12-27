# Next steps: first live run and prompt tuning

Written as a handoff for whoever picks this up next (a person or a coding assistant) on a machine where an Anthropic API key is available.

## Where things stand

- Built, tested and pushed: data layer, error injection, detection, pipeline, store, reviewer app, scoring (`pytest`: 45 passed).
- **Never run against the live API:** step 1 (propose checks), step 3 (judge) and step 4 (critic). They are tested with scripted responses only (`ReplayLLM` in `sitesignal/llm/client.py`). The request code in `AnthropicLLM.call` has not made a real call, so expect the first run to surface request or schema errors.
- Prompts are version 1 and untuned.

## Decisions already made (do not reopen without the author)

- Model: `claude-opus-5-5`, effort `high`, adaptive thinking. Same model for the product and every baseline.
- No fallback model. A refused call is a failed call and follows the normal failure handling.
- At most 20 candidates per check type go to the LLM (`--max-llm-per-type`); the rest keep rule-written text.
- No fine-tuning, no retrieval. The LLM never computes numbers or picks records.
- Seeds 1 to 9 are development seeds. Tune only on these; Stage 3 evaluation uses other seeds.
- The API key comes from a `.env` file at the repository root (copy `.env.example`; the file is git-ignored), from `ANTHROPIC_API_KEY` in the shell, or from `ant auth login`. It is never pasted into a chat or committed.

## First live run

```bash
pip install -e ".[dev]"
cp .env.example .env                         # then put the key in .env
python scripts/make_snapshot.py --cut-month 18 --seed 1
python scripts/run_pipeline.py --snapshot snapshots/m18_s1
python -m eval.score --snapshot snapshots/m18_s1 --json runs/m18_s1/score.json
streamlit run app/streamlit_app.py          # http://localhost:8501
```

Rough size: step 1 reads about 40,000 tokens once; steps 3 and 4 make up to two calls for each of about 150 capped candidates. The run prints the exact token count at the end.

The run is healthy when:

- "LLM usage" shows a non-zero call count and few failed calls.
- `findings_with_unconfirmed_citation` is 0. The citation check guarantees this, so any other value is a bug in the code, not in the prompt.

## Tuning: symptom and where to fix it

| Symptom | Fix location |
|---|---|
| The API rejects the request (parameter or schema error) | `AnthropicLLM.call` in `sitesignal/llm/client.py`; schemas in `sitesignal/schemas.py` and `sitesignal/llm/propose_checks.py` |
| Step 1 proposes checks that cannot run, or its quotes are not found in the protocol | `prompts/propose_checks_v1.md`; `normalize()` in `sitesignal/data/protocol_text.py` if the mismatch is only layout |
| High `fallback_rate` (citations fail twice) | `prompts/judge_v1.md`; `_same()` in `sitesignal/citation.py` if correct values are being rejected |
| Planted look-alikes still flagged (`hard_negatives_flagged`), or injected errors judged "not an issue" | `prompts/judge_v1.md`, `prompts/critic_v1.md`; the records the critic sees, `wider_records()` in `sitesignal/llm/critic.py` |

Rules:

- A prompt change is a new file (`judge_v2.md`); the old version stays. Update the `PROMPT` constant in the step's module.
- After each change, rerun on `m18_s1` and one other development seed and compare recall, false alarms, look-alikes flagged and fallback rate with the previous version.
- Record each change, and why, in `docs/llm_configuration.md`.

## After the first good run

- Put the first LLM results in the README status table, next to the rules-only numbers.
- Replace the screenshots in `docs/screenshots/` with ones that show LLM-explained findings, the critic verdict and the trace panel.
- Go through `docs/open_questions.md` and add what the live run raised.

## Not started (Stage 3)

Baselines A, B and C, the 48-case set, ablations, and bootstrap intervals.
