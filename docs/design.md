# SiteSignal design document

This document explains SiteSignal from the ground up: the problem, the workflow, what every file
does, and why it was built this way. It describes the code as it is on 2026-12-28.

How to read it:

- Sections 1 to 3 need no code knowledge. Read these first.
- Section 4 follows the data through every step and names the files.
- Section 5 lists the design choices, with what each one costs.
- Section 6 is a list of every file, for looking things up.

Numbers from test runs are in the [README](../README.md). The exact LLM settings are in
[`llm_configuration.md`](llm_configuration.md). Questions nobody has answered yet are in
[`open_questions.md`](open_questions.md).

## 1. The problem

A clinical trial runs at many hospitals, called **sites**. Each site types patient data into
forms: visits, side effects, medication, lab results. Some of this data is wrong or breaks the
study's rules. Examples:

- A date is mistyped, so a visit seems to happen before the patient enrolled.
- A patient takes a drug the study forbids.
- A lab value is dangerously high, but no side effect was reported.
- One site reports far fewer side effects than all the others.

**Central monitoring** means someone looks at the data of all sites from one place, finds such
problems, and writes to the site. This message is called a **query**. A query costs the site time
and becomes part of the trial record, so a wrong query has a real cost. A missed problem can cost
more.

Today this is mostly done with fixed rules that produce long lists, which a person reads line by
line. SiteSignal tries to do three things better:

1. Find the problems, including ones that need judgment.
2. Explain each one with the records behind it, and draft the query.
3. Keep the amount of reading small enough that a person can really decide every item.

## 2. The idea

Three kinds of worker, each doing what it is good at:

| Worker | Does | Never does |
|---|---|---|
| **Code** | Everything with an exact answer: comparing dates, counting, statistics, choosing which records are flagged, sorting flags into groups, checking the LLM's citations | Judge meaning |
| **LLM** | Language and judgment: reading the protocol, deciding if a flag is worth asking about, explaining, drafting the query, trying to refute its own first answer | Compute a number, choose records, change data, contact a site |
| **Person** | Every decision: which checks run, and what happens to every flag | Nothing is taken away from the person |

The reason for this split: an LLM can state a wrong number or a record that does not exist, and it
sounds just as sure as when it is right. So the LLM is only used where a person can check its work,
and code checks what code can check.

![Workflow](../stage1/workflow/workflow.png)

The diagram has three parts. **A** happens once per study. **B** runs automatically each time new
data arrives. **C** is the person's review.

## 3. Words used in the code

| Word | Meaning | In the code |
|---|---|---|
| Protocol | The study's rule book: who may join, when visits happen, which drugs are forbidden | text from `data/protocol_text.py` |
| Snapshot | The study's data as it looked on one date | `Snapshot` in `data/snapshot.py` |
| Record | One row of one form. Every record has an ID such as `AE:01-701-1015:3` | column `RECID` |
| Check | A rule that code runs over the data. Only approved checks run | `Check` in `schemas.py` |
| Flag | One record that breaks a check, with the numbers code computed. Also called candidate | `Candidate` in `schemas.py` |
| Finding | A flag plus what the LLM steps said about it and its current status | `Finding` in `schemas.py` |
| Group | Flags that are reviewed together and share one explanation and one query | `Group` in `schemas.py` |
| Citation | A record, a field and a value that the LLM says its text rests on | `Citation` in `schemas.py` |
| Query | The message to a site about one patient | `draft_query` of a group |
| Deviation | A real break of the protocol with nothing to ask, such as a visit 6 days late. It is written to a log, not sent as a query | decision `recorded` |
| Decision | What a person did with a flag: sent a query, recorded it, or closed it with a reason | table `decisions` |

The 18 check types have short codes. R means one record, S means a whole site.

| Code | Checks for | Who wrote the rule | Needs the LLM's judgment most |
|---|---|---|---|
| R1 | End date before start date | built in | |
| R2 | Study drug given after the patient left the study | built in | |
| R3 | Patient left because of a side effect, but no side effect is recorded near that date | built in | |
| R4 | Visit outside its allowed time window | from the protocol | yes |
| R5 | Patient too young to be eligible | from the protocol | |
| R6 | Prohibited medication | from the protocol | yes |
| R7 | Liver or kidney value above 3 times the limit, with no side effect reported | built in | yes |
| R8 | The same side effect entered twice | built in | yes |
| R9 | Value in the wrong unit (pounds as kilograms) | built in | |
| R10 | Impossible date, or a form date that does not match its visit | built in | |
| R11 | Digits swapped in a vital sign (140 typed as 104) | built in | yes |
| R12 | Visit took place but its vital-signs page is missing | built in | |
| S1 | Site reports far fewer side effects than other sites | built in | |
| S2 | Site's blood-pressure values are heavily rounded or too uniform | built in | |
| S3 | Site enters data much later than others (simulated data) | built in | |
| S4 | Site draws many more queries than others (simulated data) | built in | |
| S5 | Site changes many values long after entry (simulated data) | built in | |
| S6 | Late visits cluster at one site | built in | |

"From the protocol" means the rule differs per study, so the LLM proposes it in step 1.

These 18 codes are **labels**, not a limit on what runs. They exist so that flags can be sorted and
scored. What limits step 1 is something else: the three check types code knows how to run (see
step 1). The LLM may propose any number of checks. Code gives each one a label: a visit-window
check is R4, a prohibited-medication check is R6, an age range is R5, and any other range check
gets P1, P2 and so on. So a run can have several R6 checks, for example one per drug class with its
own washout time, and some P checks.

## 4. The workflow, step by step

Each step below says what happens, which files do it, and what was chosen.

### Step 0. The data (only needed because this is a challenge entry)

A real user would connect their own trial database. This project has no private data, so it builds
a realistic study from public data.

| What | File | Notes |
|---|---|---|
| Download the public CDISC pilot study (254 patients, 17 sites, an Alzheimer's drug trial) | `sitesignal/data/load.py` | Pinned to one commit. Every value stays text, the way a site typed it, so a mistyped date survives loading. The treatment arm is left out, because a monitor of a running blinded study cannot see it |
| Cut the finished study at month 12, 18 or 24, so it looks like a study still running | `sitesignal/data/snapshot.py` | Patients not yet enrolled are removed, later records are removed, end dates after the cut are blanked |
| Add operational data: when each form was entered, queries, later edits | `sitesignal/data/oplayer.py` | **Simulated.** No public dataset has this. Results on S3 to S5 only show the mechanism works |
| Plant errors and write the answer key | `sitesignal/data/inject.py` | 12 to 16 record errors, 0 to 3 site signals, and 3 "look-alikes" that seem wrong but are fine. Seeded, so a case can be rebuilt exactly |
| Put it together as one case | `sitesignal/data/case.py`, `scripts/make_snapshot.py` | Writes `snapshots/<case>/` with `clean/` (before planting), `data/` (after) and `injection_log.json` (the answer key) |

Why look-alikes: a tool that flags everything finds every error. The look-alikes measure false
alarms. One is a high lab value whose side effect is recorded under another name; two are drugs
whose names resemble a forbidden drug.

### Step 1. The LLM proposes checks from the protocol (once per study)

Files: `sitesignal/llm/propose_checks.py`, `prompts/propose_checks_v2.md`,
`sitesignal/data/protocol_text.py`, `sitesignal/checks/protocol.py`.

1. Code extracts the protocol text from the public study report with a PDF library (`pypdf`):
   pages 153 to 250, with the page footers removed. The result is plain text, about 40,000 tokens.
   The LLM never sees the PDF itself.
2. The LLM reads it and returns a list of checks. For each: a title, the rule in one sentence, the
   exact protocol sentence it comes from, and **settings** for one of three fixed check types:

   | Check type | Settings the LLM fills in | Example |
   |---|---|---|
   | `value_range` | table, column, minimum, maximum | AGE in DM at least 50 |
   | `visit_window` | which visits, how many days either side | visits 4, 5, 7, 8, 13 within 3 days |
   | `prohibited_medication` | drug names, days before enrollment | Aricept, donepezil ... within 30 days |
   | `not_executable` | none; the rule is only described | a rule about heart rate |

3. Code verifies each proposal: the quoted sentence must really be in the protocol
   (`quote_in_protocol`), and the settings must be able to run on this data (`validate_logic`).
4. A person approves or rejects each check on the **Study setup** page. If the settings cannot
   run, the Approve button is switched off until the settings are edited. If the quote was not
   found, the check shows a red "Quote NOT found in protocol" label and a warning, but the person
   can still approve it. (The scripted reviewer used in test runs is stricter: it approves only
   checks whose quote was found.) This is kept on purpose (decided by the author, 2026-12-29):
   the text taken from the PDF may be imperfect (Q23), so a real protocol sentence can fail the
   quote check, and the person who has read the protocol must be able to overrule it.

What keeps a wrong check from running, in order: the LLM's answer must fit a fixed form, so the
check type can only be one of the four names above; only three of them have code behind them;
`validate_logic` refuses settings that cannot run; a person must approve; and `run_checks` runs
approved checks only. The prompt asks for few, certain checks but sets no number.

How good is the extracted text? This is checked only indirectly. The quote check compares the LLM
with the extracted text, not the extracted text with the PDF. The three hand-written protocol
quotes are found in it. No test measures extraction quality, and a table such as the visit
schedule may come out of the PDF in a jumbled order. The person approving a check is the one who
compares it with the real protocol.

**Choice: the LLM fills in settings; it never writes code.** A person can read "AGE at least 50"
and check it against the quote. Nobody can safely review generated code at this speed. The cost: a
rule that fits none of the three types cannot run (see Q15), and the LLM does not propose the same
list every time (see Q14).

There is also a hand-written set of three protocol checks (`reference_protocol_checks` in
`checks/registry.py`). It is used when no API key is present and as the comparison for step 1.

### Step 2. Code detects flags

Files: `sitesignal/checks/registry.py` (the list of checks and `run_checks`),
`checks/standard.py` (R1 to R3, R7 to R12), `checks/protocol.py` (R4 to R6 and the three check
types), `checks/site.py` (S1 to S6).

Every approved check runs over the snapshot. Each hit becomes a flag with:

- the records it is about (`recids`) and extra records that help judge it (`context_recids`),
- a sentence written by the rule (`summary`), used when the LLM is off or fails,
- numbers computed by code (`facts`), for example how many days outside the window,
- a priority, used for sorting.

A flag's ID is built from its check type and its records (`candidate_id` in `schemas.py`). So the
same problem gets the same ID in every later snapshot. This is what lets decisions carry over.

Site checks compare each site with all other sites. Their statistics are saved as rows of a table
called `SITESTAT`, with record IDs like `SITE:701`. That way the LLM can cite a site statistic and
code can confirm it, exactly as for a patient record.

**Choice: some checks deliberately flag too much.** R6, R7, R8 and R11 cannot be decided by a rule
alone (is "Cogentin" the forbidden "Cognex"? does this side effect explain that lab value?). The
rule raises the candidate, and the LLM judges it in step 3.

### Step 2b. Code sorts flags into groups

File: `sitesignal/grouping.py`.

A month-18 snapshot has several hundred flags. Reading them one at a time is too much, and many
belong together: one patient with five late visits has one cause, and should get one query.

Rules, applied in this order:

| # | If the flag is ... | It goes to ... | Kind in the code |
|---|---|---|---|
| 1 | a site-level flag | its own group | `site` |
| 2 | one the reviewer pulled out of a list | a group per patient and check type | `separated` |
| 3 | a late visit of a patient whose late visits are **all** at most 2 days outside the window | one study-wide list | `small_deviations` |
| 4 | a late visit more than 10 days away from the patient's other late visits | a group of its own | `odd_one_out` |
| 5 | anything else | one group per patient and check type | `patient` |

Rule 3 exists because a visit 1 or 2 days late is the most common flag and almost never worth a
question. These are not sent to the LLM at all. Rule 4 exists because a visit far from the
patient's usual pattern is more likely a typing error, so it should not hide inside a group.

**Choice: group by patient and check type.** Before grouping, only the top 20 flags per check type
went to the LLM, and in the first live run 377 of 472 flags were never read. A tool that looks at
a fifth of the flags does not solve monitoring. With groups, every flag is read (except rule 3) and
every flag can get a decision. The cost: about four times more LLM spending per run.

### Step 3. The LLM judges each group

Files: `sitesignal/llm/judge.py`, `prompts/judge_v2.md`, schema `GroupJudgment` in `schemas.py`.

One call per group. The LLM receives, as JSON: the flags (labelled F1, F2 ...) with their rule and
facts, the records, and earlier decisions a person made on the same patient. It returns:

- **one answer per flag:**

  | Answer | Meaning | Allowed for |
  |---|---|---|
  | `ask` | The site should answer. When in doubt, ask | every type |
  | `record` | A real deviation, nothing to ask | visit dates (R4) only |
  | `dismiss` | The records explain it; nothing to do | every type except visit dates |

- **one explanation** for the group, in two to five sentences,
- **citations**: each record, field and value the text rests on,
- **one draft query** covering all `ask` flags and no others.

Code then checks the shape of the answer (`answer_problems`): every flag has exactly one answer,
`record` is only used for visits, an `ask` comes with a query.

**Choice: a late visit cannot be dismissed.** A visit outside its window is a deviation whatever
the reason. If the LLM answers `dismiss` for one, code reads it as `record` (`_visit_answer` in
`pipeline.py`).

### Step 3b. Code checks every citation

File: `sitesignal/citation.py`.

For each citation: does the record exist, does it have that field, is the value exactly what the
LLM wrote? Code also scans the explanation and the query for anything shaped like a record ID and
confirms it exists, so an invented ID cannot slip through in a sentence.

If anything fails, step 3 runs **once more** with the problems listed. If it fails again, the group
gets the rule-written text and is marked **manual review**. The flags are never dropped.

**Choice: check citations in code, with a fallback.** This is the main protection against the
LLM inventing evidence. The cost is small: in the live runs the fallback was used for 0 and 0.2% of
groups.

### Step 4. The critic tries to refute the "ask" flags

Files: `sitesignal/llm/critic.py`, `prompts/critic_v2.md`, `prompts/redraft_v1.md`, schema
`GroupCritique`.

A second LLM call per group, with a different job and more data. It sees the patient's other
records (side effects, medication, history, dosing, status) and must try to find a concrete reason
why each `ask` flag is **not** a problem. One verdict per flag:

| Verdict | Meaning | What code does |
|---|---|---|
| `keep` | Nothing refutes it | nothing |
| `downgrade` | It stands but is less serious | halves the priority |
| `drop` | A specific record refutes it | marks the flag "dropped by critic", **only if** the cited record passes the citation check |

If some flags of a group are dropped, the query no longer fits. The LLM rewrites it for the flags
that stay (`redraft_query` in `pipeline.py`).

**Choice: a second pass whose only job is to argue against the first.** A wrong query costs the
site time, and one model asked once tends to confirm its own flag. The critic may only drop a flag
with evidence that code confirmed; "the site probably had a reason" is not enough. If the critic
fails or its citation is wrong, the flag is kept.

### How steps 2 to 4 are tied together

File: `sitesignal/pipeline.py`. Function `run` does this:

1. Run the checks and build the groups (`plan`). No LLM call yet, so the app can show the number
   of groups and a cost estimate before anything is paid for (`Workspace.preview`).
2. A flag a person already decided keeps its decision and is not sent to the LLM.
3. For each group, build a **key**: a fingerprint of everything the LLM would be shown, plus the
   prompt and model (`result_key`). If a saved answer exists under that key, reuse it. So an
   unchanged group is never paid for twice, even after an interrupted run.
4. Send the remaining groups to the LLM, 8 at a time (`process_group`: judge, citation check,
   critic, redraft).
5. Save all groups and findings.

`sitesignal/workspace.py` connects one snapshot with its database and offers the actions the
scripts and the app need (propose checks, preview, run, redraft one query, ask the LLM about one
group).

`sitesignal/llm/client.py` is the only place that talks to the model. It fixes the model
(`claude-opus-5-5`), the effort (`high`) and the output format, and logs every call with its full
input, output, token counts and time. `ReplayLLM` in the same file is a stand-in that returns
prepared answers, so all tests run without a key or network.

### Step 5. A person reviews (the app)

Files: `sitesignal/review.py` (all rules and actions), `app/streamlit_app.py` (only draws).

The app has six pages:

| Page | What the person does there |
|---|---|
| Study setup | Proposes or loads checks, approves or rejects each, sees the cost estimate, starts the run |
| Review queue | Sees the two bulk lists and all groups to open, sorted by priority, each with a suggestion |
| Review list | Reads one bulk list visit by visit, pulls out any visit, or records all |
| Group | Sees one group: explanation, records with cited fields marked, critic's reasons, the draft query. Decides |
| Site overview | Compares sites: clinical figures, operational figures, late-visit pattern |
| Export and audit trail | Downloads queries and the deviation log; sees every decision and every LLM call |

On the Group page a person can, for the flags they tick:

- **Send query**: edit the text and send it. One query, one patient.
- **Record as deviation**: visit dates only.
- **Close, no action**: needs a written reason.
- **Redraft**: have the LLM rewrite the query for the ticked flags.
- **Ask the LLM**: send this group to the LLM now (for groups that were not read).
- **Reopen**: undo a decision.

**The two bulk lists** (`bulk_line` in `review.py`). Only visit dates can be closed in bulk:

| List | What is in it | Did the LLM read it |
|---|---|---|
| Small visit deviations | Patients whose late visits are all at most 2 days outside the window | No |
| LLM found nothing to ask | Patient groups where every late visit ended with no question: the first step said `record`, or the critic dropped the question with a confirmed record | Yes |

One click on "Record all" writes the whole list to the deviation log. Each visit is shown with its
reason first, and a visit the critic dropped says that the first review wanted to ask.

**Choice: the LLM's opinion is a suggestion, never a decision.** A flag the LLM dismissed or the
critic dropped stays in the queue until a person decides it. Progress counts only decisions by a
person.

**Choice: bulk closing only for visit dates.** A late visit recorded without a question does
little harm if it was in fact a typing error. A dismissed medication or lab flag could hide a
safety problem, so those are always opened one by one (see Q22).

**Choice: a query covers exactly the flags it was written for.** If the reviewer unticks a flag,
the app blocks sending until the text is changed or redrafted, so a query never mentions a flag
that was closed.

### Step 6. What is stored, and what happens at the next data refresh

File: `sitesignal/store.py`. One SQLite file per run: `runs/<case>/sitesignal.db`.

| Table | Holds |
|---|---|
| `checks` | Every check, its status, who approved it and when |
| `findings` | Every flag with the LLM's answer and its status |
| `groups` | Every group with its explanation, citations and query |
| `decisions` | Every decision by a person, with reviewer, time, reason and query text. Rows are only added, never changed |
| `results` | Saved LLM answers by key, so unchanged groups are reused |
| `separated` | Flags a reviewer pulled out of a list |
| `llm_calls` | Every LLM call: prompt version, model, full input and output, tokens, seconds, error |
| `meta` | Which snapshot this run belongs to |

When the next snapshot arrives, the earlier run's decisions are imported
(`Store.import_decisions`). Because flag IDs are stable, a flag that was closed last month is not
raised again and costs no LLM call. Decisions on a patient's other flags are shown to the LLM as
context.

### Step 7. Scoring (only for evaluation)

File: `eval/score.py`.

It compares a run with the answer key and prints, among others:

| Number | Meaning |
|---|---|
| found / recall | How many planted errors reach the reviewer as a problem |
| false alarms | Reported flags that match no planted error and were not in the data before planting |
| hard negatives flagged | How many of the 3 look-alikes were reported |
| fallback rate | Share of groups where the LLM's text failed twice |
| groups to open | Groups a person must open one by one. This is the workload measure |
| planted visit errors recorded | Planted visit errors that sit in a bulk list. Must be 0, or the bulk approval hides real errors |

"Pre-existing" flags are problems already in the public data before anything was planted (most are
late visits). Nobody knows if they are real, so they are left out of the score (see Q5 and Q11).

## 5. Design choices and what they cost

| # | Choice | Why | What it costs or risks |
|---|---|---|---|
| 1 | Code finds flags; the LLM only judges flags code found | The same data always gives the same flags; a missed error can be traced to a rule | The LLM cannot find a kind of error no rule looks for |
| 2 | The LLM proposes checks as settings, a person approves | Readable and checkable against the protocol quote | Only three check types; proposals vary between runs |
| 3 | Citation check in code, one retry, then rule text | The LLM cannot show invented evidence | A small share of groups falls back to plain rule text |
| 4 | A critic pass that can only drop a flag with confirmed evidence | Fewer wrong queries | Twice the LLM calls; a wrong but well-cited drop is possible, so a person still decides |
| 5 | Review in groups, no limit per check type | Every flag is read and can be decided; one cause gets one query | About 4 times the cost of the capped version (about $20 per run at month 18) |
| 6 | Bulk closing only for visit dates | Cuts the largest pile of low-risk work | A typing error in a visit date could be recorded as a plain deviation; measured by one score that must stay 0 |
| 7 | A person decides every flag; LLM dismissals stay open | Responsibility stays with a person; the audit trail shows who decided | More clicks than a tool that closes flags itself |
| 8 | Strict drug-name matching (similarity 0.85) and no skin creams | The loose match flagged 164 of 191 patients; "Vitamin E" matched "Ritalin" | A badly misspelled drug, or a tablet entered as topical, is missed (Q20) |
| 9 | Saved LLM answers and carried decisions | No double payment; last month's decisions hold | A changed prompt or model invalidates every saved answer, on purpose |
| 10 | One model, fixed effort, no fallback model, no fine-tuning, no retrieval | Results are comparable between runs and against baselines; simple to explain | A refused or failed call becomes a manual-review group instead of being answered by another model |
| 11 | Prompts are files with a version in the name | Every stored LLM call says which prompt produced it | A change means a new file and a note in the change log |
| 12 | Public data with planted errors and an answer key | No private data, and recall can be measured exactly | Planted errors are simpler than real ones; operational data is simulated |
| 13 | Rules live in `review.py`, the app only draws | The rules about what may be closed in bulk are tested without a browser | None worth noting |
| 14 | Thresholds set on untouched pilot data; seeds 1 to 9 are for development only | Keeps tuning separate from the final evaluation | Stage 3 must use other seeds |

## 6. Every file

### Product code: `sitesignal/`

| File | What it does |
|---|---|
| `schemas.py` | The shapes of all data passed between parts: Check, Candidate, Finding, Group, Citation, and the shapes of the LLM's answers. Start here when reading the code |
| `pipeline.py` | Runs steps 2 to 4 in order, handles every failure, reuses saved answers |
| `grouping.py` | Step 2b: sorts flags into groups; writes the rule-based query used as fallback |
| `citation.py` | Step 3b: confirms each cited record, field and value |
| `review.py` | Every reviewer action, the bulk-list rules, the suggestion shown in the queue, the export rows |
| `store.py` | The SQLite database |
| `workspace.py` | Ties one snapshot to its database; cost preview; actions for the app and scripts |
| `util.py` | Reads dates and numbers that may be mistyped |
| `checks/registry.py` | The list of built-in checks, the hand-written protocol checks, `run_checks` |
| `checks/standard.py` | Nine checks that hold for any study (R1 to R3, R7 to R12) |
| `checks/protocol.py` | The three check types the LLM can fill in (used for R4 to R6), and `validate_logic` |
| `checks/site.py` | Site statistics, the six site checks, thresholds |
| `llm/client.py` | The only code that calls the model; settings, logging, the test stand-in |
| `llm/propose_checks.py` | Step 1 |
| `llm/judge.py` | Step 3, and building what the LLM is shown |
| `llm/critic.py` | Step 4, and collecting the patient's wider records |
| `data/load.py` | Downloads and reads the public study |
| `data/snapshot.py` | The `Snapshot` class; cutting the study by date |
| `data/oplayer.py` | Simulated entry log, query log, audit trail |
| `data/inject.py` | Plants errors and look-alikes; writes the answer key |
| `data/case.py` | Builds one complete test case |
| `data/protocol_text.py` | Extracts the protocol text; checks that a quote appears in it |

### Around the product

| File | What it does |
|---|---|
| `app/streamlit_app.py` | The reviewer app (six pages) |
| `prompts/*.md` | The instructions given to the LLM. In use: `propose_checks_v2`, `judge_v2`, `critic_v2`, `redraft_v1`. Older versions are kept |
| `scripts/make_snapshot.py` | Builds a case: `--cut-month 18 --seed 1` |
| `scripts/run_pipeline.py` | Runs the whole pipeline from the command line; `--no-llm` for rules only |
| `eval/score.py` | Scores a run against the answer key |
| `pyproject.toml` | The Python packages needed |
| `.env.example` | Template for the API key file. The real `.env` is never committed |
| `.gitignore` | Keeps downloaded data, snapshots, run results and the key out of the repository |
| `.claude/launch.json` | Lets the Claude desktop app start the reviewer app |

### Tests: `tests/` (155 tests, no key or network needed for the LLM steps)

| File | Covers |
|---|---|
| `conftest.py` | A tiny made-up study used by most tests |
| `test_checks.py` | Every check: fires on the error, silent on the look-alike |
| `test_grouping.py` | The five grouping rules |
| `test_group_llm.py` | What the LLM is shown for a group and how its answer is checked |
| `test_pipeline.py` | Failure handling, retries, critic, redraft, saved answers, carried decisions |
| `test_review.py` | Reviewer actions, bulk-list rules, exports |
| `test_store.py` | The database |
| `test_workspace.py` | Preview, run, single-group actions |
| `test_app.py` | The app, driven page by page |
| `test_score.py` | Scoring |
| `test_pilot_case.py`, `test_pilot_sites.py` | The real pilot data end to end |

### Documents

| File | What it is |
|---|---|
| `README.md` | Overview, how to run, all results |
| `docs/design.md` | This document |
| `docs/llm_configuration.md` | Model, settings, prompts, guarantees with test names, prompt change log |
| `docs/open_questions.md` | 23 questions for the CTO, each with what was assumed |
| `docs/next_steps.md` | Handoff note: what is done, what comes next |
| `docs/superpowers/specs/2026-12-27-group-flags-design.md` | The detailed design of group review |
| `docs/superpowers/plans/2026-12-27-group-flags.md` | The task list that design was built from |
| `docs/screenshots/` | Screens of the current app; older screens in `before_grouping/` |
| `stage1/` | The Stage 1 deliverables. `workflow/workflow.png` is the current diagram; `workflow_stage1_submitted.png` is the one handed in at Stage 1 |

## 7. What the test runs show so far

Two development cases were run with the live LLM (month 18 and month 24). In both:

- 16 of 17 planted errors found, 0 false alarms, 0 of 3 look-alikes flagged.
- No citation left unconfirmed; fallback used for 0 and 0.2% of groups.
- Groups a person must open: 159 and 173, down from 283 and 356 in the first grouped run.
- Cost about $20 and $23 for a full run; a rerun only pays for groups that changed.

What these runs do **not** show:

- Each case was run once, so run-to-run variation is not measured.
- Cases use development seeds. The final evaluation needs other seeds.
- There are only two planted visit errors per case, so "no planted visit error recorded in bulk"
  is weak evidence.
- The one miss in each case is a swapped-digit value the rule's threshold does not catch (Q16).

## 8. Known limits

- The protocol text is taken from a PDF by a library and its quality is not measured. Page
  numbers are fixed for this one document, and a scanned PDF would not work (Q23).
- A rule about one lab test or vital sign cannot be proposed by the LLM as a check (Q15).
- Step 1 proposes a different list of checks on each run (Q14).
- S3, S4 and S5 run on simulated data.
- Groups the LLM suggests dismissing (other than visits) must still be opened one by one (Q22).
- One planted look-alike, Cogentin, is in fact a forbidden drug in this protocol (Q21).
- The LLM asks about roughly 4 in 10 patients with a late visit; nobody has yet read a sample to
  judge if that is too many.
