# SiteSignal

An AI-assisted central monitoring tool for clinical trials. It finds data-quality issues and site-level risk signals in trial data, explains each one with the records behind it, and drafts a query for a human reviewer to accept or reject.

Entry for the HopeAI challenge, **Data monitoring** track. Author: Keyi Yu.

## Design in one paragraph

Code does everything that has an exact answer (date logic, cross-form checks, site statistics). The LLM does language and judgment: it proposes study-specific checks from the protocol, classifies free text, explains findings, and drafts queries. A code step confirms that every record the LLM cites exists. A second LLM pass tries to refute each finding. A person approves the checks before they run and approves every query before it reaches a site.

## Stage 1 deliverables

| # | Deliverable | File |
|---|---|---|
| 1 | Problem definition and design logic (one page) | [`stage1/1_problem_definition.pdf`](stage1/1_problem_definition.pdf) |
| 2 | Workflow diagram | [`stage1/workflow/workflow.png`](stage1/workflow/workflow.png) |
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

# 3. Review the findings in the browser
streamlit run app/streamlit_app.py

# 4. Score the run against the answer key
python -m eval.score --snapshot snapshots/m18_s1

pytest          # 45 tests, no network needed for the LLM steps
```

The first run downloads the pilot data (about 20 MB) from the public CDISC repository, pinned to one commit.

### What is where

| Part | Code |
|---|---|
| Data: load, cut by date, simulated operational layer, error injection | `sitesignal/data/` |
| Step 1: LLM proposes protocol checks as structured logic | `sitesignal/llm/propose_checks.py`, `prompts/propose_checks_v1.md` |
| Step 2: detection in code (12 record-level checks, 5 site-level) | `sitesignal/checks/` |
| Step 3: LLM judges, explains, drafts the query | `sitesignal/llm/judge.py`, `prompts/judge_v1.md` |
| Step 3b: citation check in code | `sitesignal/citation.py` |
| Step 4: critic pass | `sitesignal/llm/critic.py`, `prompts/critic_v1.md` |
| Orchestration and failure handling | `sitesignal/pipeline.py` |
| Store: checks, findings, decisions, every LLM call | `sitesignal/store.py` (SQLite, `runs/<case>/sitesignal.db`) |
| Reviewer app | `app/streamlit_app.py` |
| Scoring against the injection log | `eval/score.py` |
| Questions for review | [`docs/open_questions.md`](docs/open_questions.md) |

### Status

| Item | State |
|---|---|
| Data layer, injection, detection, pipeline, store, app, scoring | Built and tested (`pytest`: 45 passed) |
| Rules-only run on three development cases | Run and scored; results below |
| Reviewer app | Driven end to end in a browser (approve checks, accept, reject with a reason, export) on rule-written findings |
| LLM steps (1, 3, 4) against the live API | **Not run yet.** The code paths, including retry, fallback and critic handling, are tested with scripted responses only. No LLM result is reported anywhere in this repository. |

Screenshots of the app on rule-written findings are in [`docs/screenshots/`](docs/screenshots).

Rules only (no LLM), three development cases. Every finding counts as reported, because nothing has judged it yet:

| Case | Subjects | Injected | Found | False alarms | Pre-existing candidates |
|---|---|---|---|---|---|
| month 12, seed 1 | 135 | 17 | 17 | 1 | 180 |
| month 18, seed 1 | 215 | 17 | 16 | 1 | 339 |
| month 24, seed 2 | 253 | 17 | 16 | 1 | 474 |
| month 18, seed 1, clean control | 215 | 0 | n/a | 1 | 340 |

The clean control has only the three planted look-alikes and no real error, so anything reported on it beyond the pre-existing candidates is a false alarm.

"Pre-existing" means the same candidate is raised on the pilot data before any error is injected; most are visits outside the protocol window (see Q5 in the open questions). They are excluded from scoring. The one false alarm in every case is the planted hard negative (a lab elevation whose adverse event is recorded under a different term), which a rule cannot tell apart and step 3 is meant to judge. Both misses are transposed digits (140 entered as 104, and 84 as 48) that are not far enough from the subject's other values to pass the check's threshold. A looser threshold finds the second one but raises 33 to 43 pre-existing candidates in those two cases instead of 10 to 12, so the stricter one is kept.

What comes next, including the first live run, is in [`docs/next_steps.md`](docs/next_steps.md).

Seeds 1 to 9 are development seeds: detector thresholds were tuned on them. Stage 3 evaluation uses other seeds.
