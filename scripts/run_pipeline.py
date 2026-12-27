"""Run SiteSignal on a snapshot.

    python scripts/run_pipeline.py --snapshot snapshots/m18_s1                 # full pipeline
    python scripts/run_pipeline.py --snapshot snapshots/m18_s1 --no-llm        # rules only

With the LLM, step 1 proposes protocol checks and a scripted reviewer approves the
ones that can run (in the app, a person approves them). Without it, the hand-written
reference protocol checks are used.
"""
import argparse
import collections
from pathlib import Path

from sitesignal.workspace import Workspace


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--snapshot", type=Path, required=True)
    p.add_argument("--run-dir", type=Path, default=None)
    p.add_argument("--no-llm", action="store_true", help="rules only: no LLM call is made")
    p.add_argument("--reference-checks", action="store_true",
                   help="use the hand-written protocol checks instead of step 1")
    p.add_argument("--no-critic", action="store_true")
    p.add_argument("--max-llm-per-type", type=int, default=20,
                   help="candidates per error type sent to the LLM, highest priority first (0 = all)")
    p.add_argument("--previous", type=Path, default=None,
                   help="run directory of the previous snapshot; its reviewer decisions carry over")
    a = p.parse_args()

    ws = Workspace(a.snapshot, a.run_dir)
    llm = None if a.no_llm else ws.llm()
    protocol_checks = [c for c in ws.store.checks() if c.kind == "protocol"]
    if a.no_llm or a.reference_checks:
        ws.use_reference_protocol_checks()
    elif not protocol_checks:
        from sitesignal.data.protocol_text import protocol_text
        proposed = ws.propose_protocol_checks(llm, protocol_text())
        approved = ws.approve_all_executable()
        print(f"Step 1: {len(proposed)} checks proposed, {len(approved)} approved by the scripted reviewer")

    previous = None
    if a.previous:
        from types import SimpleNamespace

        from sitesignal.store import Store
        previous = SimpleNamespace(store=Store(a.previous / "sitesignal.db"))

    def progress(done, total):
        if done % 10 == 0 or done == total:
            print(f"  {done}/{total} candidates processed", flush=True)

    findings = ws.run(llm, previous, use_critic=not a.no_critic,
                      max_llm_per_type=a.max_llm_per_type or None, progress=progress)
    by_status = collections.Counter(f.status for f in findings)
    print(f"{len(findings)} findings:", ", ".join(f"{k} {v}" for k, v in sorted(by_status.items())))
    print("LLM usage:", ws.store.usage())
    print(f"Stored in {ws.store.path}")


if __name__ == "__main__":
    main()
