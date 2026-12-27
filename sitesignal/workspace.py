"""A workspace ties one snapshot to its store. Used by the scripts and the app."""
from __future__ import annotations

from pathlib import Path

from sitesignal import pipeline
from sitesignal.checks.registry import builtin_checks, reference_protocol_checks
from sitesignal.data.snapshot import Snapshot
from sitesignal.llm import propose_checks as step1
from sitesignal.llm.client import LLM, AnthropicLLM
from sitesignal.schemas import Check, Finding
from sitesignal.store import Store


class Workspace:
    def __init__(self, snapshot_dir: Path | str, run_dir: Path | str | None = None):
        self.snapshot_dir = Path(snapshot_dir)
        self.run_dir = Path(run_dir) if run_dir else Path("runs") / self.snapshot_dir.name
        self.snap = Snapshot.load(self.snapshot_dir / "data")
        self.store = Store(self.run_dir / "sitesignal.db")
        self.store.set_meta(snapshot_dir=str(self.snapshot_dir), cut_date=self.snap.cut_date.strftime("%Y-%m-%d"))
        self.store.save_checks(builtin_checks())  # standard and site checks: on by default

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
    def run(self, llm: LLM | None, previous: "Workspace | None" = None, **kw) -> list[Finding]:
        prev = previous.store.latest_decisions() if previous else None
        return pipeline.run(self.snap, self.store.checks(), self.store, llm, previous_decisions=prev, **kw)
