# Next steps: live comparison and prompt tuning

Written as a handoff for whoever picks this up next (a person or a coding assistant) on a machine where an Anthropic API key is available.

## Where things stand

- Built and tested: data layer, error injection, detection, grouping, pipeline, store, reviewer app, scoring (`pytest`: 155 passed).
- **Flags are now reviewed in groups (2026-12-27), and the live comparison is done** on month 18 seed 1 and month 24 seed 2: every pass mark below is met. Results are in the README and in the "Effect" column of `docs/llm_configuration.md`.
- **Changed after that comparison and rerun live (2026-12-27):** the prohibited-medication check is stricter (name match 0.85, no topical medication, flag text covers use during the study), and a dismissed late visit is read as "record". All pass marks still met (16 of 17 found, 0 false alarms, 0 look-alikes flagged, fallback rate 0, no planted visit error recorded in bulk). `groups_to_open` 283 to 185 and 356 to 204; medication flags 451 to 125 and 450 to 52. Only the 66 and 38 changed groups were paid for, about $4.80 and $2.65. The stores from before this rerun are in `runs/m18_s1-v2_before_med_fix` and `runs/m24_s2-v2_before_med_fix` (git-ignored).
- **Changed after the rerun, no LLM call needed:** a late visit whose question the critic dropped joins the "LLM found nothing to ask" line. **Next: score both cases again** (`python -m eval.score ...`, no pipeline run, no cost) and report `groups_to_open` (expected about 159 and 173) and `planted_visit_errors_recorded` (must be 0).
- **First live runs done (2026-12-26)** on month 18 seed 1 and month 24 seed 2: no failed calls, fallback rate 0, no unconfirmed citations, 16 of 17 found, 0 false alarms in both. They were made before grouping. Results are in the README; the one prompt change is in `docs/llm_configuration.md`.
- `AnthropicLLM.call` needed no change. The first run stopped in detection on a proposed check for a column that does not exist; fixed in `validate_logic` and in the step 1 prompt.
- Step 1 is on prompt version 2. Steps 3 and 4 are on version 2, written for groups; the live comparison called for no change.

## Decisions already made (do not reopen without the author)

- Model: `claude-opus-5-5`, effort `high`, adaptive thinking. Same model for the product and every baseline.
- No fallback model. A refused call is a failed call and follows the normal failure handling.
- Every group is read by the LLM except small visit deviations (at most 2 days outside the window), which are recorded in bulk.
- An ordinary late visit is recorded, not queried. Visits the LLM found nothing to ask about can be recorded in one approval.
- No fine-tuning, no retrieval. The LLM never computes numbers or picks records.
- Seeds 1 to 9 are development seeds. Tune only on these; Stage 3 evaluation uses other seeds.
- The API key comes from a `.env` file at the repository root (copy `.env.example`; the file is git-ignored), from `ANTHROPIC_API_KEY` in the shell, or from `ant auth login`. It is never pasted into a chat or committed.

## Live comparison: before and after grouping

```bash
git pull && pip install -e ".[dev]"
for c in "18 1" "24 2"; do set -- $c; [ -d snapshots/m$1_s$2 ] || python scripts/make_snapshot.py --cut-month $1 --seed $2; done
python scripts/run_pipeline.py --snapshot snapshots/m18_s1
python -m eval.score --snapshot snapshots/m18_s1 --json runs/m18_s1-v2/score.json
python scripts/run_pipeline.py --snapshot snapshots/m24_s2
python -m eval.score --snapshot snapshots/m24_s2 --json runs/m24_s2-v2/score.json
```

The old runs in `runs/m18_s1` and `runs/m24_s2` are kept; new results go to the folders ending in `-v2` (if there is no old run, to the folder without `-v2`). The run prints a rough cost before it starts: $18.96 for month 18 and $23.65 for month 24 in these runs, close to the actual cost. To try it cheaply first, add `--max-llm-groups 10`; those groups are not paid for again in the full run.

| Measure | Before (both cases) | Pass mark | Month 18 seed 1 | Month 24 seed 2 |
|---|---|---|---|---|
| `found` | 16 of 17 | at least 16 | 16 | 16 |
| `false_alarms` | 0 | 0 | 0 | 0 |
| `hard_negatives_flagged` | 0 | report | 0 | 0 |
| `fallback_rate` | 0 | report | 0 | 0.002 |
| `groups_to_open`, `queries_drafted` | not measured | report | 283, 154 | 356, 158 |
| `planted_visit_errors_recorded` | not measured | report; if not 0, the bulk line hides a real error | 0 | 0 |
| Cost | about $5 and $6 | report | about $20 | about $23 |

Done on 2026-12-27; all pass marks met, so no prompt was tuned. Step 1 ran again and proposed different checks (9 and 7 approved, against 10 and 11 before), so flag counts are not comparable one to one.

If the comparison is repeated and a pass mark is missed, tune the prompts as described below.

## Setting up on a new machine

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env                         # then put the key in .env
python scripts/make_snapshot.py --cut-month 18 --seed 1
python scripts/run_pipeline.py --snapshot snapshots/m18_s1
python -m eval.score --snapshot snapshots/m18_s1 --json runs/m18_s1/score.json
streamlit run app/streamlit_app.py          # http://localhost:8501
```

Rough size: step 1 reads about 40,000 tokens once; steps 3 and 4 make up to two calls for each group. The run prints the exact token count at the end.

The run is healthy when:

- "LLM usage" shows a non-zero call count and few failed calls.
- `groups_with_unconfirmed_citation` is 0. The citation check guarantees this, so any other value is a bug in the code, not in the prompt.

## Tuning: symptom and where to fix it

| Symptom | Fix location |
|---|---|
| The API rejects the request (parameter or schema error) | `AnthropicLLM.call` in `sitesignal/llm/client.py`; schemas in `sitesignal/schemas.py` and `sitesignal/llm/propose_checks.py` |
| Step 1 proposes checks that cannot run, or its quotes are not found in the protocol | `prompts/propose_checks_v2.md`; `normalize()` in `sitesignal/data/protocol_text.py` if the mismatch is only layout |
| High `fallback_rate` (citations or the answer set fail twice) | `prompts/judge_v2.md`; `_same()` in `sitesignal/citation.py` if correct values are being rejected |
| Planted look-alikes still flagged (`hard_negatives_flagged`), or injected errors dismissed or recorded | `prompts/judge_v2.md`, `prompts/critic_v2.md`; the records the critic sees, `wider_records()` in `sitesignal/llm/critic.py` |

Rules:

- A prompt change is a new file (`judge_v3.md`); the old version stays. Update the `PROMPT` constant in the step's module.
- After each change, rerun on `m18_s1` and one other development seed and compare recall, false alarms, look-alikes flagged and fallback rate with the previous version.
- Record each change, and why, in `docs/llm_configuration.md`.

## After the first good run

- Open: replace the screenshots, which show a run without a key, with ones from the live run.
- Done: Q14 to Q16 added to `docs/open_questions.md`.
- Open: decide Q14 (step 1 proposes a different set of checks on each run) before Stage 3, since it affects recall on prohibited medication.
- Open: run-to-run agreement over 3 runs, as planned in `docs/llm_configuration.md`, has not been measured.

## Not started (Stage 3)

Baselines A, B and C, the 48-case set, ablations, and bootstrap intervals.
