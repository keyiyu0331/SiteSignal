"""The pipeline: detect and group (code) -> judge (LLM) -> citation check (code) -> critic (LLM).

Guarantees, each covered by a test:
- A flag is never lost. Whatever the LLM does, a finding is stored for it, in one group.
- An answer that fails the checks (citations, or not one allowed answer per flag) is retried
  once with the problems listed. After a second failure the group carries rule-written text
  and is marked for manual review.
- The critic runs once per group. A "drop" or "downgrade" whose citations fail the check is
  rejected, for that flag only. A critic call that errors twice keeps every flag.
- The query always covers exactly the flags in `query_covers`. If the critic drops some of
  them, the query is written again for the rest.
- A decided flag costs no LLM call and keeps its decision.
- An unchanged, undecided group is not sent to the LLM twice, even if a run was interrupted.
"""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from sitesignal.checks.registry import run_checks
from sitesignal.citation import check_citations
from sitesignal.data.snapshot import Snapshot
from sitesignal.grouping import build_groups, rule_query
from sitesignal.llm import client
from sitesignal.llm import critic as critic_step
from sitesignal.llm import judge as judge_step
from sitesignal.llm.client import LLM, LLMError
from sitesignal.schemas import Candidate, Check, Finding, Group
from sitesignal.store import Store


def rule_finding(cand: Candidate, group_id: str = "") -> Finding:
    """A flag without an LLM answer."""
    return Finding(candidate=cand, group_id=group_id)


def _by_id(findings: list[Finding]) -> dict[str, Candidate]:
    return {f.candidate.id: f.candidate for f in findings}


def earlier_decisions(group: Group, candidates: list[Candidate], decided: dict[str, dict]) -> list[dict]:
    """Decisions already made on this patient's other flags of the same type, as context."""
    if group.usubjid is None:
        return []
    return [{"summary": c.summary, "decision": decided[c.id]["decision"], "reason": decided[c.id]["reason"]}
            for c in sorted(candidates, key=lambda c: c.id)
            if c.id in decided and c.usubjid == group.usubjid and c.error_type == group.error_type]


def result_key(snap: Snapshot, group: Group, findings: list[Finding], checks: dict[str, Check],
               decided: list[dict], use_critic: bool) -> str:
    """Identifies everything the LLM would be shown for this group, and how it would be asked."""
    cands = _by_id(findings)
    prompts = [judge_step.PROMPT, critic_step.PROMPT, judge_step.REDRAFT_PROMPT]
    parts = [judge_step.build_group_input(snap, group, cands, checks, decided),
             critic_step.wider_records(snap, group, cands, set()),
             prompts, [client.load_prompt(p) for p in prompts], client.MODEL, client.EFFORT, use_critic]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _judge(llm, snap, group, findings, checks, decided) -> tuple[Group, list[Finding]]:
    """Step 3 and 3b: at most two attempts, then rule-written text."""
    cands, errors = _by_id(findings), []
    for _ in range(2):
        try:
            j = judge_step.judge_group(llm, snap, group, cands, checks, decided, previous_errors=errors or None)
        except LLMError as e:
            errors = [f"LLM call failed: {e}"]
            continue
        errors = (judge_step.answer_problems(group, j)
                  + check_citations(snap, j.citations, (j.explanation, j.draft_query)))
        if not errors:
            answers = {a.flag: a.answer for a in j.answers}
            by_flag = {fid: _visit_answer(group, answers[label]) for fid, label in judge_step.labels(group).items()}
            ask = [i for i in group.flag_ids if by_flag[i] == "ask"]
            group = group.model_copy(update=dict(
                explanation=j.explanation, citations=j.citations, draft_query=j.draft_query if ask else "",
                query_covers=ask, explained_by="llm", manual_review=False, citation_errors=[], not_reviewed=False))
            return group, [Finding(candidate=f.candidate, group_id=group.id, answer=by_flag[f.candidate.id],
                                   explained_by="llm",
                                   status="not_issue" if by_flag[f.candidate.id] == "dismiss" else "open")
                           for f in findings]
    ordered = [cands[i] for i in group.flag_ids]
    group = group.model_copy(update=dict(
        explanation="\n".join(c.summary for c in ordered), citations=[], draft_query=rule_query(group.kind, ordered),
        query_covers=group.flag_ids, explained_by="rule", manual_review=True, citation_errors=errors,
        not_reviewed=False))
    return group, [Finding(candidate=f.candidate, group_id=group.id, manual_review=True, citation_errors=errors)
                   for f in findings]


def _visit_answer(group: Group, answer: str) -> str:
    """A visit outside its window is a deviation whatever the reason, so it cannot be dismissed."""
    return "record" if group.error_type == "R4" and answer == "dismiss" else answer


def _critique(llm, snap, group, findings) -> bool:
    """Step 4: one pass over the "ask" flags. Changes `findings`. False if the call failed twice."""
    verdicts = None
    for _ in range(2):
        try:
            verdicts = critic_step.critique_group(llm, snap, group, _by_id(findings), group.query_covers).verdicts
            break
        except LLMError:
            continue
    label = judge_step.labels(group)
    for f in findings:
        if f.candidate.id not in group.query_covers:
            continue
        if verdicts is None:
            f.critic_reason = "Critic call failed twice; flag kept."
            continue
        mine = [v for v in verdicts if v.flag == label[f.candidate.id]]
        if len(mine) != 1:
            f.critic_reason = "The critic did not give exactly one verdict for this flag; flag kept."
            continue
        v = mine[0]
        f.critic_reason, f.critic_citations, f.critic_verdict = v.reason, v.citations, v.verdict
        if v.verdict == "keep":
            continue
        errors = check_citations(snap, v.citations, (v.reason,), require_one=v.verdict == "drop")
        if errors:
            f.critic_verdict = "rejected"
            f.citation_errors = [f"Critic: {e}" for e in errors]
        elif v.verdict == "drop":
            f.status = "dropped_by_critic"
        else:
            f.candidate = f.candidate.model_copy(update={"priority": round(f.candidate.priority * 0.5, 3)})
    return verdicts is not None


def redraft_query(llm: LLM, snap: Snapshot, group: Group, findings: list[Finding], checks: dict[str, Check],
                  flag_ids: list[str]) -> Group:
    """Write the query again for `flag_ids` only. Two attempts, then a rule-written query."""
    cands, errors = _by_id(findings), []
    flag_ids = [i for i in group.flag_ids if i in set(flag_ids)]
    for _ in range(2):
        try:
            d = judge_step.redraft(llm, snap, group, cands, checks, flag_ids, previous_errors=errors or None)
        except LLMError as e:
            errors = [f"LLM call failed: {e}"]
            continue
        errors = check_citations(snap, d.citations, (d.draft_query,))
        if not d.draft_query.strip():
            errors.append("The query is empty.")
        if not errors:
            return group.model_copy(update={"draft_query": d.draft_query, "query_covers": flag_ids})
    return group.model_copy(update=dict(
        draft_query=rule_query(group.kind, [cands[i] for i in flag_ids]), query_covers=flag_ids,
        manual_review=True, citation_errors=errors))


def process_group(llm: LLM, snap: Snapshot, group: Group, findings: list[Finding], checks: dict[str, Check],
                  decided: list[dict], store: Store, use_critic: bool = True) -> tuple[Group, list[Finding]]:
    """Run the LLM steps on one group, and save the result if every step worked."""
    key = result_key(snap, group, findings, checks, decided, use_critic)
    group, findings = _judge(llm, snap, group, findings, checks, decided)
    critic_ok = True
    if use_critic and group.explained_by == "llm" and group.query_covers:
        critic_ok = _critique(llm, snap, group, findings)
        dropped = {f.candidate.id for f in findings if f.status == "dropped_by_critic"}
        kept = [i for i in group.query_covers if i not in dropped]
        if not kept:
            group = group.model_copy(update={"draft_query": "", "query_covers": []})
        elif dropped:
            group = redraft_query(llm, snap, group, findings, checks, kept)
    group = group.model_copy(update={"priority": max(f.candidate.priority for f in findings)})
    if group.explained_by == "llm" and not group.manual_review and critic_ok:
        store.save_result(key, {"group": group.model_dump(), "findings": [f.model_dump() for f in findings]})
    return group, findings


def plan(snap: Snapshot, checks: list[Check], store: Store):
    """Detection and grouping, without any LLM call.

    Returns (all candidates, latest decisions, groups).
    """
    candidates = run_checks(snap, checks)
    decided = store.latest_decisions()
    return candidates, decided, build_groups(candidates, set(decided), store.separated())


def run(snap: Snapshot, checks: list[Check], store: Store, llm: LLM | None = None, *,
        use_critic: bool = True, max_llm_groups: int | None = None, workers: int = 8,
        progress=lambda done, total: None) -> list[Finding]:
    """Run approved checks, group the flags, run the LLM steps per group, store and return the flags.

    `max_llm_groups` limits how many groups are sent to the LLM, highest priority first.
    The rest carry rule-written text and are marked as not reviewed.
    """
    candidates, decided, groups = plan(snap, checks, store)
    by_id, by_check = {c.id: c for c in candidates}, {c.id: c for c in checks}

    out_findings: list[Finding] = []
    for c in candidates:
        if c.id in decided:   # decided before: no new LLM call, no new alert
            f = store.finding(c.id) or rule_finding(c)
            status = {"rejected": "suppressed"}.get(decided[c.id]["decision"], decided[c.id]["decision"])
            out_findings.append(f.model_copy(update={"candidate": c, "group_id": "", "status": status}))

    # A decided flag stays on record even if its check no longer raises it (for example, switched off).
    out_findings += [f.model_copy(update={"group_id": ""}) for i in decided
                     if i not in by_id and (f := store.finding(i))]

    out_groups, jobs = [], []
    for g in groups:
        fs = [rule_finding(by_id[i], g.id) for i in g.flag_ids]
        if llm is None or g.kind == "small_deviations":
            out_groups.append(g)
            out_findings += fs
            continue
        context = earlier_decisions(g, candidates, decided)
        saved = store.result(result_key(snap, g, fs, by_check, context, use_critic))
        if saved:
            # The text is reused; what the group is (its kind and ID) comes from this run.
            out_groups.append(Group.model_validate(saved["group"] | {"id": g.id, "kind": g.kind}))
            for x in saved["findings"]:
                f = Finding.model_validate(x | {"group_id": g.id})
                if f.answer and f.answer != _visit_answer(g, f.answer):   # saved before that rule
                    f = f.model_copy(update={"answer": "record", "status": "open"})
                out_findings.append(f)
        elif max_llm_groups is not None and len(jobs) >= max_llm_groups:
            out_groups.append(g.model_copy(update={"not_reviewed": True}))
            out_findings += fs
        else:
            jobs.append((g, fs, context))

    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [pool.submit(process_group, llm, snap, g, fs, by_check, ctx, store, use_critic) for g, fs, ctx in jobs]
        for done, fut in enumerate(futures, 1):
            g, fs = fut.result()
            out_groups.append(g)
            out_findings += fs
            progress(done, len(futures))
    finally:   # on an interruption, do not start the groups still waiting
        pool.shutdown(wait=True, cancel_futures=True)

    store.clear_findings()
    for g in out_groups:
        store.save_group(g)
    for f in out_findings:
        store.save_finding(f)
    return out_findings
