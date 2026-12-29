# SiteSignal: status report and questions (draft, 2026-12-29)

From: Keyi Yu. Track: Data monitoring. Repository: `keyiyu0331/SiteSignal`, branch `main-6ycx7j`.

**What I need from you:** answers to the six questions in section 4, and a yes or no on the plan
in section 5. Everything else is background.

## 1. What SiteSignal is

A central monitoring tool for clinical trials. It finds data problems and site-level risk signals,
explains each one with the records behind it, and drafts the query to the site.

The work is split three ways. Code finds the problems and does all the counting. The LLM judges
which ones are worth a question, explains them and drafts the query. A person approves the checks
and decides every flag. Code confirms every record the LLM cites.

The workflow is in [`stage1/workflow/workflow.png`](../stage1/workflow/workflow.png). The full
design, with every choice and its cost, is in [`design.md`](design.md).

## 2. What works today

The whole pipeline runs, from the protocol to exported queries, with a reviewer app. It was run
with the live LLM (Claude Opus 5.5) on two test cases. The data is the public CDISC pilot study,
cut by date to look like a running study, with planted errors and an answer key.

| | Month 18 case | Month 24 case |
|---|---|---|
| Patients / sites | 215 / 17 | 253 / 17 |
| Planted errors found | 16 of 17 | 16 of 17 |
| False alarms | 0 | 0 |
| Planted look-alikes wrongly flagged | 0 of 3 | 0 of 3 |
| LLM citations code could not confirm | 0 | 0 |
| Flags raised | 468 | 530 |
| Groups a person must open one by one | 159 | 173 |
| Queries drafted | 143 | 146 |
| LLM cost of a full run | about $20 | about $23 |

Rules alone, without the LLM, find the same errors but report one false alarm per case and give
no explanation or query. The LLM removes that false alarm and does the writing.

Two changes mattered most:

- **Review in groups.** At first only the top 20 flags per check type went to the LLM, and 377 of
  472 flags were never read. Now flags are grouped by patient and check type, and every group is
  read. Late visits with nothing to ask can be recorded with one approval.
- **Less review work.** The first grouped run left 283 and 356 groups to open. A stricter
  drug-name match and better handling of late visits brought this to 159 and 173, with the same
  detection results.

## 3. What is not shown yet

- Each case was run once. I have not measured how much results change between runs.
- Both cases use development seeds, the ones the checks were tuned on.
- The Stage 3 evaluation is not started: the baselines, the larger case set, the ablations.
- One error per case is missed: swapped digits in a vital sign (140 typed as 104) that the rule's
  threshold does not catch.
- Operational data (entry times, queries, audit trail) is simulated, because no public dataset
  has it. Three site checks depend on it.
- Planted errors are simpler than real ones. No real monitor has used the tool.

## 4. Questions I need answered

All 23 open questions are in [`open_questions.md`](open_questions.md). These six decide what I
build next. Each says what I assumed.

| # | Question | What I assumed | Why it matters |
|---|---|---|---|
| Q7 | Which error types matter most to a working central monitor? | All 18 types count equally | Tells me where to spend the remaining time |
| Q18, Q17 | May a monitor record late visits in bulk: those at most 2 days late without the LLM, and those the LLM read and found nothing to ask about? | Yes, for visit dates only | This is the largest cut in review work. If the answer is no, about 65 more groups per case must be opened |
| Q22 | May flags the LLM suggests dismissing (not visits) also be closed together? | No, each is opened | Would cut the work further, but touches safety-relevant checks |
| Q4 | Is simulated operational data acceptable evidence for three of the site checks? | Yes, if clearly labelled | If not, I drop those three checks from the evaluation |
| Q11, Q5 | How should problems already in the public data be scored? 27% of scheduled visits are outside the protocol window before anything is planted | Left out of scoring | Changes every precision figure |
| Q1, Q2 | What are the Stage 2 and Stage 3 deadlines, and is there a cost ceiling? A full evaluation of 48 cases would cost roughly $1,000 at today's cost per run | No date known; cost not capped | Decides how large the Stage 3 evaluation can be |

Two things I found that you may want to know:

- **Q23.** The protocol is turned from PDF to text by a library, and nothing measures how well.
  How do sponsors hand over a protocol in practice?
- **Q14.** The LLM proposes a slightly different list of protocol checks on each run. A person
  approves them, so this is controlled, but results between runs are not one to one.

## 5. Plan until the conference on 13 January

| When | What |
|---|---|
| By 2 January | Your feedback. A short demo video for review |
| 3 to 8 January | Changes from your feedback. Each case run three times, to measure variation. One new case on a seed the checks have not seen |
| 9 to 11 January | Final demo, slides, rehearsal |
| 13 January | Five-minute presentation |

Not planned before the conference unless you say otherwise: the full 48-case evaluation and the
baselines.
