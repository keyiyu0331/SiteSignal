"""Score a run against the injection log.

    python -m eval.score --snapshot snapshots/m18_s1

Scoring is per flag. A flag counts as REPORTED when it would reach the reviewer as a
problem: the LLM answered "ask" or "record", it was not sent to the LLM, or a person
sent a query about it or recorded it. Flags the LLM dismissed or the critic dropped
are not reported. The site visit pattern (S6) is not an injected type and is not scored.

Each reported finding is one of:
  true positive   same error type as an injected error, same subject or site, and
                  at least one record in common
  pre-existing    the same candidate is raised on the snapshot before injection
                  (an issue already in the pilot data); excluded from scoring
  side effect     a consequence of a site-level injection in another check (deleting
                  a site's adverse events also removes the event behind a
                  discontinuation); excluded from scoring
  false alarm     anything else, including a flagged hard negative
"""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

from sitesignal.checks.registry import run_checks
from sitesignal.checks.site import rebuild_statistics
from sitesignal.citation import check_citations
from sitesignal.data.snapshot import Snapshot
from sitesignal.review import bulk_line, flags_by_group, nothing_to_ask, undecided
from sitesignal.schemas import ERROR_TYPES, Finding
from sitesignal.store import OldRunError, Store
from sitesignal.workspace import default_run_dir, visit_flags

REPORTED = {"open", "accepted", "recorded"}
NOT_SCORED = {"S6"}
SIDE_EFFECTS = {"S1": {"R3", "R7"}, "S2": {"R11"}}


def _matches(f: Finding, entry: dict) -> bool:
    c = f.candidate
    etype = entry.get("would_be", entry["type"])
    same_unit = c.usubjid == entry["usubjid"] if entry["usubjid"] else c.siteid == entry["siteid"]
    return c.error_type == etype and same_unit and bool(set(c.recids) & set(entry["recids"]))


def score(snapshot_dir: Path, run_dir: Path | None = None) -> dict:
    run_dir = run_dir or default_run_dir(snapshot_dir)
    store = Store(run_dir / "sitesignal.db")
    findings = [f for f in store.findings() if f.candidate.error_type not in NOT_SCORED]
    log = json.loads((snapshot_dir / "injection_log.json").read_text())["entries"]
    positives = [e for e in log if not e["negative"]]
    negatives = [e for e in log if e["negative"]]

    clean = Snapshot.load(snapshot_dir / "clean")
    approved = [c.model_copy() for c in store.checks()]
    pre_existing = {c.id for c in run_checks(clean, approved)}
    injected_sites = {e["type"]: set() for e in log if e["level"] == "site"}
    for e in log:
        if e["level"] == "site":
            injected_sites[e["type"]].add(e["siteid"])

    snap = Snapshot.load(snapshot_dir / "data")
    rebuild_statistics(snap, store.checks(), visit_flags(store))

    found: dict[str, bool] = {e["id"]: False for e in positives}
    raised: dict[str, bool] = {e["id"]: False for e in positives}   # raised by the rules at all
    per_type = collections.defaultdict(lambda: collections.Counter())
    false_alarms, hard_neg_flagged, recorded = [], [], set()

    for f in findings:
        c = f.candidate
        hit = next((e for e in positives if _matches(f, e)), None)
        if hit:
            raised[hit["id"]] = True
            if c.error_type == "R4" and nothing_to_ask(f):
                recorded.add(hit["id"])
        if f.status not in REPORTED:
            continue
        if hit:
            found[hit["id"]] = True
            per_type[c.error_type]["tp_findings"] += 1
            continue
        if c.id in pre_existing:
            per_type[c.error_type]["pre_existing"] += 1
            continue
        if any(c.error_type in SIDE_EFFECTS.get(t, ()) and c.siteid in sites for t, sites in injected_sites.items()):
            per_type[c.error_type]["side_effect"] += 1
            continue
        per_type[c.error_type]["false_alarm"] += 1
        false_alarms.append(f)
        neg = next((e for e in negatives if _matches(f, e)), None)
        if neg:
            hard_neg_flagged.append(neg["id"])

    rows = []
    for t in ERROR_TYPES:
        n = sum(1 for e in positives if e["type"] == t)
        tp = sum(1 for e in positives if e["type"] == t and found[e["id"]])
        k = per_type[t]
        if n or k:
            rows.append({"type": t, "name": ERROR_TYPES[t], "injected": n, "found": tp,
                         "raised_by_rules": sum(1 for e in positives if e["type"] == t and raised[e["id"]]),
                         "false_alarms": k["false_alarm"], "pre_existing": k["pre_existing"],
                         "side_effects": k["side_effect"]})
    tp_e, n_e = sum(found.values()), len(positives)
    tp_f = sum(per_type[t]["tp_findings"] for t in per_type)
    fa = len(false_alarms)
    groups, by_group = store.groups(), flags_by_group(store)
    sent = [g for g in groups if g.explained_by == "llm" or g.manual_review]
    bad_citation = sum(bool(check_citations(snap, g.citations, (g.explanation, g.draft_query)))
                       for g in groups if g.explained_by == "llm")
    to_open = [g for g in groups if undecided(by_group.get(g.id, [])) and not bulk_line(g, by_group[g.id])]
    summary = {
        "subjects": len(snap["DM"]),
        "injected": n_e, "found": tp_e,
        "recall": round(tp_e / n_e, 3) if n_e else None,
        "precision": round(tp_f / (tp_f + fa), 3) if n_e and tp_f + fa else None,   # undefined on a clean control
        "false_alarms": fa,
        "false_alarms_per_100_subjects": round(100 * fa / len(snap["DM"]), 2),
        "hard_negatives": len(negatives), "hard_negatives_flagged": len(hard_neg_flagged),
        "flags_total": len(findings),
        "flags_reported": sum(f.status in REPORTED for f in findings),
        "flags_dismissed": sum(f.status == "not_issue" for f in findings),
        "dropped_by_critic": sum(f.status == "dropped_by_critic" for f in findings),
        "critic_verdicts_rejected_by_citation_check": sum(f.critic_verdict == "rejected" for f in findings),
        "fallback_rate": round(sum(g.manual_review for g in sent) / len(sent), 3) if sent else None,
        "groups_with_unconfirmed_citation": bad_citation,
        "groups_total": len(groups), "groups_reviewed_by_llm": len(sent),
        "groups_to_open": len(to_open),
        "queries_drafted": sum(g.kind != "small_deviations" and bool(g.draft_query.strip()) for g in groups),
        "planted_visit_errors_recorded": len(recorded),
        "llm_usage": store.usage(),
    }
    if summary["recall"] and summary["precision"]:
        summary["f1"] = round(2 * summary["recall"] * summary["precision"] / (summary["recall"] + summary["precision"]), 3)
    return {"summary": summary, "per_type": rows,
            "missed": [e for e in positives if not found[e["id"]]],
            "false_alarm_list": [{"id": f.candidate.id, "type": f.candidate.error_type,
                                  "unit": f.candidate.usubjid or f.candidate.siteid,
                                  "summary": f.candidate.summary} for f in false_alarms]}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--snapshot", type=Path, required=True)
    p.add_argument("--run-dir", type=Path, default=None)
    p.add_argument("--json", type=Path, default=None, help="also write the full result here")
    a = p.parse_args()
    try:
        r = score(a.snapshot, a.run_dir)
    except OldRunError as e:
        raise SystemExit(str(e))
    print(f"{'type':<5}{'injected':>9}{'found':>7}{'raised':>8}{'false':>7}{'pre-exist':>11}{'side-eff':>10}  name")
    for row in r["per_type"]:
        print(f"{row['type']:<5}{row['injected']:>9}{row['found']:>7}{row['raised_by_rules']:>8}"
              f"{row['false_alarms']:>7}{row['pre_existing']:>11}{row['side_effects']:>10}  {row['name']}")
    print()
    for k, v in r["summary"].items():
        print(f"{k:<45}{v}")
    for e in r["missed"]:
        print(f"MISSED {e['id']} {e['type']} {e['usubjid'] or e['siteid']}: {e['detail']}")
    for f in r["false_alarm_list"]:
        print(f"FALSE ALARM {f['type']} {f['unit']}: {f['summary'][:140]}")
    if a.json:
        a.json.write_text(json.dumps(r, indent=2))


if __name__ == "__main__":
    main()
