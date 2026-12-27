"""A workspace ties one snapshot to its store. Used by the scripts and the app."""
from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from sitesignal import pipeline
from sitesignal.checks import site
from sitesignal.checks.registry import builtin_checks, reference_protocol_checks
from sitesignal.data.snapshot import Snapshot
from sitesignal.llm import client, critic, judge
from sitesignal.llm import propose_checks as step1
from sitesignal.llm.client import LLM, AnthropicLLM
from sitesignal.schemas import DECIDED, Candidate, Check, Finding, Group
from sitesignal.store import Store, is_old_run

CHARS_PER_TOKEN = 3.5          # rough, for the cost estimate only
OUTPUT_TOKENS_PER_CALL = 1000


def default_run_dir(snapshot_dir: Path | str) -> Path:
    """runs/<name>, or runs/<name>-v2 if runs/<name> was made before flags were grouped."""
    base = Path("runs") / Path(snapshot_dir).name
    return base.with_name(base.name + "-v2") if is_old_run(base / "sitesignal.db") else base


def visit_flags(store: Store) -> list[Candidate]:
    return [f.candidate for f in store.findings() if f.candidate.error_type == "R4"]


class Preview(NamedTuple):
    flags: int
    groups: int
    llm_groups: int      # groups that would be sent to the LLM
    dollars: float       # rough cost


class Workspace:
    def __init__(self, snapshot_dir: Path | str, run_dir: Path | str | None = None):
        self.snapshot_dir = Path(snapshot_dir)
        self.run_dir = Path(run_dir) if run_dir else default_run_dir(snapshot_dir)
        old = Path("runs") / self.snapshot_dir.name
        self.old_run_dir = old if not run_dir and old != self.run_dir else None
        self.snap = Snapshot.load(self.snapshot_dir / "data")
        self.store = Store(self.run_dir / "sitesignal.db")
        self.store.set_meta(snapshot_dir=str(self.snapshot_dir), cut_date=self.snap.cut_date.strftime("%Y-%m-%d"))
        self.store.save_checks(builtin_checks())  # standard and site checks: on by default
        site.rebuild_statistics(self.snap, self.store.checks(), visit_flags(self.store))

    def llm(self) -> LLM:
        return AnthropicLLM(log=self.store.log_llm_call)

    # -- step 1 ------------------------------------------------------------------
    def propose_protocol_checks(self, llm: LLM, protocol: str) -> list[Check]:
        """Ask the LLM for protocol checks and store them as proposals (not yet running)."""
        checks = step1.propose_checks(llm, protocol, self.snap.tables)
        self.store.save_checks(checks, replace_status=True)
        return checks

    def use_reference_protocol_checks(self, reviewer: str = "reference set") -> None:
        """Load the hand-written protocol checks, approved (rules-only reference, or no API key)."""
        for c in reference_protocol_checks():
            self.store.decide_check(c, "approved", reviewer)

    def approve_all_executable(self, reviewer: str = "scripted reviewer") -> list[Check]:
        """Scripted approval for unattended evaluation runs: approve every proposal that
        can run and whose protocol quote was verified. In the app a person does this."""
        done = []
        for c in self.store.checks():
            if c.status == "proposed" and step1.can_approve(c, self.snap.tables) and c.quote_verified:
                self.store.decide_check(c, "approved", reviewer)
                done.append(c)
        return done

    # -- steps 2-4 ---------------------------------------------------------------
    def preview(self, use_critic: bool = True) -> Preview:
        """What a run would review and roughly cost. No LLM call is made and nothing is stored."""
        checks = {c.id: c for c in self.store.checks()}
        candidates, decided, groups = pipeline.plan(self.snap, list(checks.values()), self.store)
        by_id = {c.id: c for c in candidates}
        n, chars, calls = 0, 0, 0
        for g in groups:
            if g.kind == "small_deviations":
                continue
            findings = [pipeline.rule_finding(by_id[i], g.id) for i in g.flag_ids]
            context = pipeline.earlier_decisions(g, candidates, decided)
            if self.store.result(pipeline.result_key(self.snap, g, findings, checks, context, use_critic)):
                continue
            n, calls = n + 1, calls + 1
            chars += (len(judge.build_group_input(self.snap, g, by_id, checks, context))
                      + len(client.load_prompt(judge.PROMPT)))
            if use_critic:
                calls += 1
                chars += (len(critic.build_group_input(self.snap, g, by_id, g.flag_ids))
                          + len(client.load_prompt(critic.PROMPT)))
        dollars = (chars / CHARS_PER_TOKEN * client.PRICE_IN + calls * OUTPUT_TOKENS_PER_CALL * client.PRICE_OUT) / 1e6
        return Preview(len(candidates), len(groups), n, round(dollars, 2))

    def run(self, llm: LLM | None, previous: Store | None = None, **kw) -> list[Finding]:
        """Run approved checks. `previous` is the earlier snapshot's store; its decisions carry over."""
        if previous:
            self.store.import_decisions(previous)
        return pipeline.run(self.snap, self.store.checks(), self.store, llm, **kw)

    # -- one group, from the app ---------------------------------------------------
    def _open_part(self, group_id: str) -> tuple[Group, list[Finding], dict[str, Check]]:
        """The group reduced to its undecided flags."""
        group = self.store.group(group_id)
        findings = [f for f in map(self.store.finding, group.flag_ids) if f.status not in DECIDED]
        if not findings:
            raise ValueError("Every flag of this group is already decided.")
        part = group.model_copy(update={"flag_ids": [f.candidate.id for f in findings]})
        return part, findings, {c.id: c for c in self.store.checks()}

    def redraft(self, llm: LLM, group_id: str, flag_ids: list[str]) -> Group:
        """Write the query again for the selected flags."""
        part, findings, checks = self._open_part(group_id)
        new = pipeline.redraft_query(llm, self.snap, part, findings, checks, flag_ids)
        new = new.model_copy(update={"flag_ids": self.store.group(group_id).flag_ids})
        self.store.save_group(new)
        return new

    def ask_llm(self, llm: LLM, group_id: str) -> Group:
        """Send one group to the LLM now. Decided flags stay as they are."""
        part, findings, checks = self._open_part(group_id)
        context = pipeline.earlier_decisions(
            part, [f.candidate for f in self.store.findings()], self.store.latest_decisions())
        new, answered = pipeline.process_group(llm, self.snap, part, findings, checks, context, self.store)
        new = new.model_copy(update={"flag_ids": self.store.group(group_id).flag_ids})
        self.store.save_group(new)
        for f in answered:
            self.store.save_finding(f)
        return new
