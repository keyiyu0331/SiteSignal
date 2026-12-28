# SiteSignal

An AI-assisted central monitoring tool for clinical trials. It finds data-quality issues and site-level risk signals in trial data, explains each one with the records behind it, and drafts a query for a human reviewer to accept or reject.

Entry for the HopeAI challenge, **Data monitoring** track. Author: Keyi Yu.

## Design in one paragraph

Code does everything that has an exact answer (date logic, cross-form checks, site statistics). The LLM does language and judgment: it proposes study-specific checks from the protocol, classifies free text, explains findings, and drafts queries. A code step confirms that every record the LLM cites exists. A second LLM pass tries to refute each finding. Related flags are reviewed as one group, so every flag can end with a decision. A person approves the checks before they run and approves every query before it reaches a site.

A full explanation of the workflow, every file and the design choices is in [`docs/design.md`](docs/design.md).

## Stage 1 deliverables

| # | Deliverable | File |
|---|---|---|
| 1 | Problem definition and design logic (one page) | [`stage1/1_problem_definition.pdf`](stage1/1_problem_definition.pdf) |
| 2 | Workflow diagram | [`stage1/workflow/workflow.png`](stage1/workflow/workflow.png), updated for the Stage 2 product on 2026-12-28. The diagram as submitted at Stage 1 is [`workflow_stage1_submitted.png`](stage1/workflow/workflow_stage1_submitted.png) |
| 3 | Product mockup (clickable, open in a browser) | [`stage1/mockup/index.html`](stage1/mockup/index.html), screenshots in [`stage1/mockup/screenshots/`](stage1/mockup/screenshots) |
| 4 | Evaluation plan | [`stage1/4_evaluation_plan.pdf`](stage1/4_evaluation_plan.pdf) |

The PDFs and the diagram are rendered from the HTML sources next to them.

## Data

- **Clinical data:** the public CDISC SDTM/ADaM pilot study (CDISCPILOT01), from [`cdisc-org/sdtm-adam-pilot-project`](https://github.com/cdisc-org/sdtm-adam-pilot-project). No private patient data is used.
- **Setting:** the study is cut by date into rolling snapshots, raw-style errors are injected with a seeded script, and an operational layer (entry log, query log, audit trail) is simulated, because no public dataset includes one.
- **Mockup:** site and subject counts and adverse-event rates are from the pilot data. The findings, injected errors, and operational figures shown are illustrative.

## LLM configuration

See [`docs/llm_configuration.md`](docs/llm_configuration.md).

## Stage 2: the working product

### Quick start

```bash
pip install -e ".[dev]"

# 1. Build a case: the pilot study cut at month 18, with seeded errors and the answer key
python scripts/make_snapshot.py --cut-month 18 --seed 1        # writes snapshots/m18_s1/

# 2. Run the pipeline
cp .env.example .env    # then put your Anthropic API key in .env (git-ignored)
#    alternatives: set ANTHROPIC_API_KEY in the shell, or `ant auth login` (https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)
python scripts/run_pipeline.py --snapshot snapshots/m18_s1
#    without a key, the rules still run:  python scripts/run_pipeline.py --snapshot snapshots/m18_s1 --no-llm

# 3. Decide every flag, in groups, in the browser
streamlit run app/streamlit_app.py

# 4. Score the run against the answer key
python -m eval.score --snapshot snapshots/m18_s1

pytest          # 155 tests, no network needed for the LLM steps
```

The first run downloads the pilot data (about 20 MB) from the public CDISC repository, pinned to one commit.

### What is where

| Part | Code |
|---|---|
| Data: load, cut by date, simulated operational layer, error injection | `sitesignal/data/` |
| Step 1: LLM proposes protocol checks as structured logic | `sitesignal/llm/propose_checks.py`, `prompts/propose_checks_v2.md` |
| Step 2: detection in code (12 record-level checks, 6 site-level) | `sitesignal/checks/` |
| Step 2b: flags sorted into groups, in code | `sitesignal/grouping.py` |
| Step 3: LLM judges a group, explains it, drafts one query | `sitesignal/llm/judge.py`, `prompts/judge_v2.md`, `prompts/redraft_v1.md` |
| Step 3b: citation check in code | `sitesignal/citation.py` |
| Step 4: critic pass | `sitesignal/llm/critic.py`, `prompts/critic_v2.md` |
| Orchestration and failure handling | `sitesignal/pipeline.py` |
| Store: checks, flags, groups, decisions, every LLM call | `sitesignal/store.py` (SQLite, `runs/<case>/sitesignal.db`) |
| Reviewer actions, bulk lines, exports | `sitesignal/review.py` |
| Reviewer app | `app/streamlit_app.py` |
| Scoring against the injection log | `eval/score.py` |
| Questions for review | [`docs/open_questions.md`](docs/open_questions.md) |

### How flags are reviewed

A flag is one record that breaks a rule. Code sorts flags into groups, and each group is decided together:

| Group | LLM reads it | What the reviewer does |
|---|---|---|
| Small visit deviations: patients whose flagged visits are all at most 2 days outside the window | No | One approval writes them all to the deviation log |
| Visits where the LLM steps ended with nothing to ask: the first step said so, or the critic dropped its question | Yes | One approval writes them all to the deviation log |
| One patient and one type of problem | Yes, one call plus the critic | Send one query, record, or close with a reason |
| A visit more than 10 days from the patient's other flagged visits | Yes | Same, on its own |
| A site-level signal | Yes | A note to the monitoring lead |

Only visit dates can be closed in bulk. A flag counts as decided only when a person decides it; the LLM dismissing it is not enough. Before a run, the app shows how many groups go to the LLM and a rough cost. A group that has not changed is not sent to the LLM again, also after an interrupted run. The design is in [`docs/superpowers/specs/2026-12-27-group-flags-design.md`](docs/superpowers/specs/2026-12-27-group-flags-design.md).

Runs made before this change are kept but not shown. New results go to `runs/<case>-v2/`.

### Status

| Item | State |
|---|---|
| Data layer, injection, detection, pipeline, store, app, scoring | Built and tested (`pytest`: 155 passed) |
| Group review | Built and tested. Run against the live API on two development cases (2026-12-27); results below |
| Rules-only run on three development cases | Run and scored; results below |
| Reviewer app | Driven end to end in a browser (load checks, run, record in bulk, change a query, send, export) without a key |
| LLM steps (1, 3, 4) against the live API | Live runs done on two development cases, before grouping (2026-12-26, version 1 of the step 3 and 4 prompts) and with grouping (2026-12-27, version 2); results below. One run per case each time, so run-to-run variation is not measured yet. |

Screenshots of the app are in [`docs/screenshots/`](docs/screenshots). They show a month 18 run without a key, so all text on them is written by rules, not by the LLM. Older screens are kept in [`docs/screenshots/before_grouping/`](docs/screenshots/before_grouping): 1 to 3b from the first live run, 4 and 5 from an earlier run without the LLM.

Rules only (no LLM), three development cases, the same before and after grouping. They form 101, 162 and 220 groups. Every finding counts as reported, because nothing has judged it yet:

| Case | Subjects | Injected | Found | False alarms | Pre-existing candidates |
|---|---|---|---|---|---|
| month 12, seed 1 | 135 | 17 | 17 | 1 | 174 |
| month 18, seed 1 | 215 | 17 | 16 | 1 | 331 |
| month 24, seed 2 | 253 | 17 | 16 | 1 | 463 |
| month 18, seed 1, clean control | 215 | 0 | n/a | 1 | 332 |

The clean control has only the three planted look-alikes and no real error, so anything reported on it beyond the pre-existing candidates is a false alarm.

"Pre-existing" means the same candidate is raised on the pilot data before any error is injected; most are visits outside the protocol window (see Q5 in the open questions). They are excluded from scoring. The one false alarm in every case is the planted hard negative (a lab elevation whose adverse event is recorded under a different term), which a rule cannot tell apart and step 3 is meant to judge. Both misses are transposed digits (140 entered as 104, and 84 as 48) that are not far enough from the subject's other values to pass the check's threshold. A looser threshold finds the second one but raises 33 to 43 pre-existing candidates in those two cases instead of 10 to 12, so the stricter one is kept.

Full pipeline with the LLM (`claude-opus-5-5`, effort `high`), first live runs, **before grouping**, one run per case. Protocol checks come from step 1 and are approved by the scripted reviewer; at most 20 candidates per check type went to the LLM:

| Case | Injected | Found | False alarms | Look-alikes flagged (of 3) | Judged not an issue | Dropped by critic | Fallback rate | Unconfirmed citations | LLM calls (failed) | Tokens in / out |
|---|---|---|---|---|---|---|---|---|---|---|
| month 18, seed 1 | 17 | 16 | 0 | 0 | 17 | 16 | 0.0 | 0 | 174 (0) | 703,575 / 112,031 |
| month 24, seed 2 | 17 | 16 | 0 | 0 | 17 | 16 | 0.0 | 0 | 213 (0) | 851,276 / 144,388 |

Reading these numbers:

- The planted look-alike that rules alone report as a false alarm is now judged "not an issue", so false alarms go from 1 to 0 in both cases. No injected error was judged away or dropped.
- The one miss in each case is the same kind as in the rules-only run: a transposed-digit value that is not far enough from the subject's other values for the check to raise it, so the LLM never sees it. One of them (140 as 104) is inside the subject's other values; the other (84 as 48) is well below them, and the check is too strict for it.
- Pre-existing candidates are still excluded from scoring, and most of them (visits outside the window) were beyond the 20-per-type cap, so they kept rule-written text. Grouping removes that cap.
- Step 1 does not propose the same set of checks on every run (see Q14 in the open questions).

The same two cases **with grouping** (2026-12-27, version 2 of the step 3 and 4 prompts), one run per case. Every group goes to the LLM except small visit deviations:

| Case | Injected | Found | False alarms | Look-alikes flagged (of 3) | Flags / groups | Groups read by LLM | Groups to open | Queries drafted | Planted visit errors recorded in bulk | Fallback rate | Unconfirmed citations | LLM calls (failed) | Tokens in / out | Cost |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| month 18, seed 1 | 17 | 16 | 0 | 0 | 794 / 322 | 321 | 283 | 154 | 0 | 0.0 | 0 | 546 (0) | 2,536,716 / 506,651 | about $20 |
| month 24, seed 2 | 17 | 16 | 0 | 0 | 928 / 404 | 403 | 356 | 158 | 0 | 0.002 | 0 | 671 (0) | 3,022,749 / 564,184 | about $23 |

Reading these numbers:

- Detection quality is unchanged by grouping: 16 of 17 found, no false alarms and no look-alike flagged in both cases, and the same transposed-digit miss in each.
- No planted visit error ended up in a bulk "record" line, so the bulk approval did not hide a real error in these two runs.
- Cost is about four times the runs before grouping (about $5 and $6), because every group is now read instead of at most 20 candidates per check type. The cost shown before the run ($18.96 and $23.65) was close to the actual figure.
- Step 1 ran again and proposed different protocol checks from the runs before grouping (month 18: 12 proposed, 9 approved, against 13 and 10; month 24: 9 proposed, 7 approved, against 14 and 11). The flag counts are therefore not comparable one to one with the earlier runs.

What these two runs showed about the review work, and what was changed afterwards (2026-12-27; rerun live the same day, results below the list):

- 283 and 356 groups were left to open one by one. Most came from the prohibited-medication checks: 451 and 450 flags, on 164 and 190 patients. The name match was so loose that "Vitamin E" matched Ritalin and "Calcium" matched Valium, and skin creams were flagged under rules about systemic drugs.
- The name match now allows for a misspelling only (similarity at least 0.85, before 0.7), and medication with the route "TOPICAL" is skipped. With the hand-written checks this removes 6, 8 and 11 medication flags in the three cases, none of them planted. The effect on the checks step 1 proposes is in the table below.
- The flag text for a prohibited medication now says the rule also holds during the study, and code reports whether the medication was started on or after enrollment.
- 25 and 30 single late visits were suggested for dismissal. A visit outside its window is a deviation whatever the reason, so code now reads "dismiss" as "record" for visit dates. These visits join the "LLM found nothing to ask" line, where a person approves them.

Rerun after these changes (2026-12-27), same protocol checks as the grouped runs above (step 1 was not run again). Only groups whose flags or flag text changed were sent to the LLM:

| Case | Found | False alarms | Look-alikes flagged (of 3) | Medication flags | Flags / groups | Groups to open | Queries drafted | Planted visit errors recorded in bulk | Fallback rate | Unconfirmed citations | Groups sent to the LLM again | Added calls (failed) | Added tokens in / out | Added cost |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| month 18, seed 1 | 16 of 17 | 0 | 0 | 451 to 125 | 794 / 322 to 468 / 224 | 283 to 185 | 154 to 143 | 0 | 0.0 | 0 | 66 | 132 (0) | 650,493 / 110,549 | about $4.80 |
| month 24, seed 2 | 16 of 17 | 0 | 0 | 450 to 52 | 928 / 404 to 530 / 252 | 356 to 204 | 158 to 146 | 0 | 0.0 | 0 | 38 | 75 (0) | 360,216 / 60,257 | about $2.65 |

Detection is unchanged (the injected prohibited medication is still found in both cases, and the miss is the same transposed-digit value). The stricter medication check removes 326 and 398 flags, and the groups left to open one by one fall by about a third (month 18) and over 40% (month 24).

One more change after this rerun (2026-12-27, no LLM call needed; scored on the live results the same day): the 25 and 30 single late visits had not been dismissed by the first LLM step. It wanted to ask the site, and the critic dropped the question with a record that code confirmed. Such visits now join the "LLM found nothing to ask" line too, with the critic's reason and a note that the first step wanted to ask. Scored on the stored answers, this moves 26 and 31 groups and leaves 159 and 173 to open (before: 185 and 204). No planted visit error is recorded in bulk, and found, false alarms and look-alikes flagged are unchanged (16 of 17, 0, 0). If the critic wrongly drops a planted visit error, scoring counts it as missed and as recorded in bulk.

What comes next is in [`docs/next_steps.md`](docs/next_steps.md).

Seeds 1 to 9 are development seeds: detector thresholds were tuned on them. Stage 3 evaluation uses other seeds.
