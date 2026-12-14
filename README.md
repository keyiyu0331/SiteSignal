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

## Status

Stage 1 is design only. The pipeline, the error-injection script, and the evaluation harness are not built yet.
