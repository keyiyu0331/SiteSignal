"""The pipeline: detect (code) -> judge (LLM) -> citation check (code) -> critic (LLM).

Guarantees, each covered by a test:
- A candidate is never lost. Whatever the LLM does, a finding is stored for it.
- Citation check failure: step 3 is retried once with the problems listed. After a
  second failure the finding carries the rule-written explanation and is marked for
  manual review.
- The critic runs once, with no loop back. A "drop" or "downgrade" whose citations
  fail the check is rejected and the finding is kept. A critic call that errors twice
  keeps the finding.
- A finding the reviewer already rejected is not raised again; an accepted one keeps
  its decision.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from sitesignal.checks.registry import run_checks
from sitesignal.citation import check_citations
from sitesignal.data.snapshot import Snapshot
from sitesignal.llm import critic as critic_step
from sitesignal.llm import judge as judge_step
from sitesignal.llm.client import LLM, LLMError
from sitesignal.schemas import Candidate, Check, Citation, Finding
from sitesignal.store import Store

FALLBACK_QUERY = "{summary} Please review the record(s) {records} and confirm or correct the data."


def rule_finding(cand: Candidate, manual_review: bool = False, errors: list[str] | None = None) -> Finding:
    """A finding written entirely by rule: used as the fallback and when the LLM is not run."""
    return Finding(
        candidate=cand, classification="issue", explanation=cand.summary,
        draft_query=FALLBACK_QUERY.format(summary=cand.summary, records=", ".join(cand.recids[:3])),
        explained_by="rule", manual_review=manual_review, citation_errors=errors or [])


def judge_with_citation_check(llm: LLM, snap: Snapshot, cand: Candidate, check: Check | None) -> Finding:
    """Step 3 and 3b: at most two attempts, then the rule-written fallback."""
    errors: list[str] = []
    for attempt in range(2):
        try:
            j = judge_step.judge(llm, snap, cand, check, previous_errors=errors or None)
        except LLMError as e:
            errors = [f"LLM call failed: {e}"]
            continue
        errors = check_citations(snap, j.citations, (j.explanation, j.draft_query))
        if not errors:
            return Finding(candidate=cand, classification=j.classification, explanation=j.explanation,
                           citations=j.citations, draft_query=j.draft_query, explained_by="llm",
                           status="not_issue" if j.classification == "not_issue" else "open")
    return rule_finding(cand, manual_review=True, errors=errors)


def apply_critic(llm: LLM, snap: Snapshot, f: Finding) -> Finding:
    """Step 4: one pass. Only an evidence-backed verdict can change the finding."""
    verdict = None
    for attempt in range(2):
        try:
            verdict = critic_step.critique(llm, snap, f)
            break
        except LLMError:
            continue
    if verdict is None:
        f.critic_verdict, f.critic_reason = "not_run", "Critic call failed twice; finding kept."
        return f
    f.critic_reason, f.critic_citations = verdict.reason, verdict.citations
    if verdict.verdict == "keep":
        f.critic_verdict = "keep"
        return f
    errors = check_citations(snap, verdict.citations, (verdict.reason,), require_one=verdict.verdict == "drop")
    if errors:
        f.critic_verdict = "rejected"
        f.citation_errors += [f"Critic: {e}" for e in errors]
        return f
    f.critic_verdict = verdict.verdict
    if verdict.verdict == "drop":
        f.status = "dropped_by_critic"
    else:
        f.candidate.priority = round(f.candidate.priority * 0.5, 3)
    return f


def process(llm: LLM | None, snap: Snapshot, cand: Candidate, check: Check | None, use_critic: bool = True) -> Finding:
    if llm is None:
        return rule_finding(cand)
    f = judge_with_citation_check(llm, snap, cand, check)
    if use_critic and f.explained_by == "llm" and f.status == "open":
        f = apply_critic(llm, snap, f)
    return f


def run(snap: Snapshot, checks: list[Check], store: Store, llm: LLM | None = None, *,
        use_critic: bool = True, max_llm_per_type: int | None = None,
        previous_decisions: dict[str, dict] | None = None, workers: int = 8,
        progress=lambda done, total: None) -> list[Finding]:
    """Run approved checks and the LLM steps; store and return the findings.

    `max_llm_per_type` caps how many candidates of one error type go to the LLM
    (highest priority first). The rest are stored with the rule-written text.
    """
    candidates = run_checks(snap, checks)
    by_id = {c.id: c for c in checks}
    decided = {**(previous_decisions or {}), **store.latest_decisions()}

    jobs, findings, seen_per_type = [], [], {}
    for cand in candidates:
        d = decided.get(cand.id)
        if d:  # carried over from an earlier review: no new LLM call, no new alert
            f = store.finding(cand.id) or rule_finding(cand)
            f.candidate = cand
            f.status = "suppressed" if d["decision"] == "rejected" else "accepted"
            findings.append(f)
            continue
        n = seen_per_type.get(cand.error_type, 0)
        seen_per_type[cand.error_type] = n + 1
        use_llm = llm is not None and (max_llm_per_type is None or n < max_llm_per_type)
        jobs.append((cand, llm if use_llm else None))

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(process, l, snap, c, by_id.get(c.check_id), use_critic) for c, l in jobs]
        for fut in futures:
            findings.append(fut.result())
            done += 1
            progress(done, len(futures))

    store.clear_findings()
    for f in findings:
        store.save_finding(f)
    return findings
