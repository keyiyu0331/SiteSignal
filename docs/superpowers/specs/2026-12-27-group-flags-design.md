# Group flags so every flag ends with a decision

Status: approved by the author on 2026-12-27. Not built yet.

## Why

In the first live run (month 18, seed 1) code raised 472 flags. The LLM reviewed about 95, because only the
top 20 per check type are sent to it. The other 377 stayed in the queue with template text, and nobody would
read them one by one. SiteSignal is meant to handle a study's data monitoring, not part of it.

A monitor should be able to open SiteSignal, work through a manageable list, and know at the end that
**every flag has a decision**.

## Words used here

- **Check:** a rule, such as "patients must be at least 50".
- **Flag:** one record that breaks a rule. Raised by code. Today's "finding" is one flag.
- **Group:** one or more flags reviewed and decided together.

## Goals

1. Every flag belongs to exactly one group, and every group that needs judgment is read by the LLM. The
   20-per-type limit goes away.
2. A group about one patient gets one query, not one query per flag.
3. Visit-date deviations with nothing to ask can be closed in bulk without a query: the small ones, and the
   larger ones the LLM read and found nothing to ask about.
4. The app shows how many flags have a decision and how many are left.

## Non-goals

- Showing whether a site's correction resolved an earlier query in the next snapshot. Decisions keep carrying
  over by flag ID as they do today.
- Reusing one approved set of protocol checks across snapshots.
- New checks, changed detection thresholds, a pipeline overview page.

## Must not happen

- A flag disappears, or is closed without being countable and listed.
- A safety or eligibility flag is closed in bulk.
- A query to a site mentions a patient at another site.
- The LLM decides which flags are in a group, or writes the list of records.

## Approaches considered

| | Trade-off |
|---|---|
| **A. Group, and close small deviations in bulk (chosen by the author)** | Short list, one query per patient. A typing error of 1 or 2 days could be missed. |
| B. The LLM reads every flag on its own | Most thorough per flag. About $25 per run, a long list, and patterns across one patient's flags are not visible. |
| Keep the limit and run repeatedly | No design change. The user has to decide 20 at a time, and small deviations still each get a query. |

A was chosen because a late visit cannot be corrected, so most of those flags need a record, not a query.

## How groups are formed (code only, same result every time)

Applied to undecided flags, in this order:

1. **Site-level flags (S1 to S5):** each is its own group.
2. **Visit-date flags (R4) of a patient whose flags are all at most 2 days outside the window:** these go into
   one study-wide **small deviations** group. "Days outside" is counted beyond the allowed window.
3. **Odd ones out (R4):** for a patient with at least 3 visit-date flags, a flag whose days from plan differ
   from the median of that patient's other flags by more than 10 days gets its own group.
4. **Everything else:** one group per patient and check type.

A patient with both small and larger deviations keeps all of them in the patient group, so the LLM sees the
whole pattern. Example: patient 01-710-1408 was 5 to 7 days late at all nine visits, which suggests one cause,
possibly a wrong Baseline date.

Rules 2 and 3 look at **all** of a patient's visit-date flags, including ones already decided. So a small
deviation left over from a patient with larger ones never slips into the small-deviations group on a later run.

Measured on the rules-only results:

| Case | Flags | Small-deviation flags closed in bulk | Visit groups per patient | Odd ones out | Other groups | Total groups |
|---|---|---|---|---|---|---|
| month 12, seed 1 | 198 | 26 | 57 | 3 | 45 | 106 |
| month 18, seed 1 | 356 | 44 | 106 | 5 | 57 | 169 |
| month 24, seed 2 | 495 | 59 | 138 | 14 | 74 | 227 |

A live run has more drug flags, so expect somewhat more groups.

## What happens to each group

| Group | LLM reads it | Result |
|---|---|---|
| Small deviations | No | One line in the queue with the full list behind it. One approval writes every flag to the deviation log |
| Patient groups, odd ones out | Yes, one call plus the critic | One query, or no query (see below) |
| Site-level | Yes, as today | Note to the monitoring lead, as today |

For a patient group the LLM receives every flag with its rule text, the numbers computed by code, and the
records. It returns:

- for **each flag**, one of: **ask** (the site should answer), **record** (a real deviation with nothing to ask;
  allowed for visit-date flags only), **dismiss** (the records explain it);
- one explanation of the whole group, with citations;
- one query covering all "ask" flags, or none.

**When a visit-date flag is "ask"** (decided by the author): only when something suggests an error in the data.
That means the date looks mistyped, the visit is far from the patient's usual pattern, or all visits are shifted by
a similar amount. An ordinary late visit, such as one visit 6 days late with nothing else unusual, is "record". The
trade-off is that the reason for an ordinary late visit is not collected.

Code then:

- confirms every flag in the group got exactly one answer, and that "record" was used only where allowed. A
  breach counts as a failed attempt, the same as a failed citation;
- runs the citation check as today: one retry, then rule-written text marked for manual review;
- attaches the list of records to the query, so the LLM cannot leave one out or add one.

The critic runs once per group, only when at least one flag is "ask". It gives a verdict per flag. Existing
rules stay: a drop needs a confirmed citation, and a failed critic call changes nothing.

**When flags leave a group after its query was written** (the critic drops one, or the reviewer unticks one),
the text could still mention them. If the critic drops a flag, code asks the LLM once more for a query covering the
remaining flags. If the reviewer unticks one, "Send query" stays disabled until they edit the text or press
"Redraft", which makes one LLM call. A redraft goes through the same citation check.

There is no per-type limit. Before a run, the app shows how many groups will go to the LLM and an estimated
cost. An optional overall limit remains for testing; groups beyond it are labelled "not reviewed by the LLM".
If the LLM is off, grouping still happens and groups carry rule-written text.

**Visit groups with nothing to ask** (decided by the author): patient groups where the LLM answered "record" for every
flag appear together as one line, "LLM found nothing to ask", with each patient's flags and the LLM's reason behind
it. One approval writes them all to the deviation log. A group stays out of this line, and is opened on its own, if it
has any "ask" or "dismiss" answer, is an odd one out, is marked for manual review, or was not read by the LLM. The
trade-off is that the reviewer relies on the LLM for visits they did not open.

Added 2026-12-27 after the live runs (decided by the author): a visit counts as "nothing to ask" also when the first
step answered "ask" and the critic dropped that question with a citation code confirmed. In the live runs this was the
usual way a late visit ended without a query. The list shows the critic's reason for such a visit and says that the
first step wanted to ask. A "dismiss" answer for a visit is read as "record".

## Site patterns

When visits outside the window cluster at one site, code adds one site-level flag for the monitoring lead: at
least 5 patients affected, a rate at least 1.5 times the other sites, and p below 0.001 (Fisher's exact test).
On the development cases this picks site 716 at months 12 and 18, and sites 705, 708, 714 and 716 at month 24
(corrected 2026-12-27; the first version missed 705 and 714). It is in addition
to the patient groups, because only the site can confirm one patient's dates. It is not an injected error type,
so it is excluded from scoring.

## What the reviewer does

The queue lists groups instead of flags, with a counter: "210 of 472 flags decided".

```
  120 of 356 flags decided                                         [ Open groups v ]

  Small visit deviations     26 patients, 44 flags   Record all, no query   [Record all] [Review list]
  LLM found nothing to ask   (n) patients, (n) flags Record all, no query   [Record all] [Review list]
  01-710-1408  Visit dates   9 flags                 Ask the site: 1 query  [Open]
  01-705-1393  Visit dates   1 flag, odd one out     Ask the site: 1 query  [Open]
  01-715-1085  Lab, no event 1 flag        (safety)  Ask the site: 1 query  [Open]
```

Opening a group shows its flags in one table with the LLM's answer for each, the explanation, the evidence,
the editable query and the trace. The reviewer can:

- **Send query:** queues the query for the ticked flags;
- **Record as deviation:** writes the ticked flags to the deviation log (visit-date flags only);
- **Close, no action:** needs a reason;
- untick a flag to leave it undecided;
- **Review separately** (from either bulk line): moves the ticked flags into a group per patient, with
  rule-written text (or the LLM's, if it read them) and an optional "Ask the LLM" button. The move is remembered on later runs. This is how a
  suspected typing error of 1 or 2 days gets its own query. A query never covers more than one patient.

Apart from the two "Record all" lines, every action applies to one opened group. Any check type not named in this document, including new protocol
checks the LLM proposes, is treated as never closed in bulk.

Decisions are stored per flag, with the group's query or reason. A flag is **decided** once a person has done one
of the above, or it was closed in an earlier run. The LLM dismissing a flag, or the critic dropping it, does not
count: a person still confirms.

**Never closed in bulk** (agreed with the author): dosing after leaving the study (R2), leaving because of an
unrecorded side effect (R3), below the minimum age (R5), banned medication (R6), abnormal lab with no side effect
recorded (R7). They may be grouped per patient, but a person opens each group.

Exports: queries (one row per query, listing its records) and a deviation log (one row per flag, with who
approved it and when).

## Running again

- Decided flags are not regrouped and cost no LLM call. A new flag for the same patient forms a new group, with
  the earlier ones shown as context.
- Re-running the same snapshot keeps the stored LLM result of an undecided group if everything the LLM was shown
  is unchanged. A new snapshot always gets fresh LLM results; only reviewer decisions carry over.
- Run databases from before this change are not converted. The app says so and asks for a new run; it does not
  delete them.

## Evaluation

- Scoring stays per flag. "Ask" and "record" count as reported; "dismiss" and a confirmed critic drop do not.
  Small-deviation flags count as reported, because they are shown and logged.
- Before and after are compared on month 18 seed 1 and month 24 seed 2: planted errors found, false alarms,
  look-alikes flagged, fallback rate, number of queries, number of items the reviewer must open, cost.
- It must not find fewer planted errors than the first live run (16 of 17 in both cases) or raise more false
  alarms (0).
- Reported separately: how many planted visit-date errors ended as "record" instead of "ask". Scoring counts both as
  found, so this shows whether the bulk line hides real errors.
- New prompt versions are `judge_v2` and `critic_v2`; the change is recorded in `docs/llm_configuration.md`.

## Constraints

- Detection stays in code. The LLM does not compute numbers, choose records, or change data.
- Same model and effort as now. No new dependency.
- Live runs happen on the author's computer; everything else is tested with scripted responses.

## Left to the builder

File layout, database tables, wording of the prompts, exact screen layout, how the cost estimate is computed.
