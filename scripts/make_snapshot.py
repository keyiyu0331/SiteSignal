"""Build a snapshot case with injected errors.

    python scripts/make_snapshot.py --cut-month 18 --seed 1
"""
import argparse
import collections
from pathlib import Path

from sitesignal.data.case import build_case
from sitesignal.data.load import load_pilot


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--cut-month", type=int, default=18, choices=[12, 18, 24])
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--clean-control", action="store_true",
                   help="inject hard negatives only (a clean control case)")
    p.add_argument("--out", type=Path, default=None)
    a = p.parse_args()

    name = f"m{a.cut_month}_s{a.seed}" + ("_clean" if a.clean_control else "")
    out = a.out or Path("snapshots") / name
    info = build_case(load_pilot(), a.cut_month, a.seed, out, a.clean_control)
    counts = collections.Counter(e["type"] for e in info["entries"])
    print(f"Wrote {out}: {info['subjects']} subjects at {info['sites']} sites")
    print("Injected:", ", ".join(f"{k} x{v}" for k, v in sorted(counts.items())))


if __name__ == "__main__":
    main()
