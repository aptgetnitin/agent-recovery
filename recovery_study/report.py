"""Turns a finished run's traces into the published results folder.

Usage, from the repository root:
    python -m recovery_study.report main

Writes results/<name>/: runs.csv (the kit's input), summary.csv, paired.csv and
primary.csv (from the kit's scorer), checks.csv (grading and handoff checks the
kit does not compute) and episodes.jsonl (every row with its hidden ledger).
"""

import csv
import json
import shutil
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

from kit import recovery as kit_scorer  # supplied starter scorer, not written here
from recovery_study.controller import FAULTS, POLICIES


def load_traces(run: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(run.glob("traces/*.json"))]


def checks(traces: list[dict]) -> list[dict]:
    """Per policy and fault: do the three ways of reading the final state agree?"""
    cells = defaultdict(list)
    for trace in traces:
        cells[trace["row"]["policy"], trace["row"]["fault"]].append(trace)
    table = []
    for policy in POLICIES:
        for fault in FAULTS:
            group = cells[policy, fault]
            extras = [t["extra"] for t in group]
            table.append(
                {
                    "policy": policy,
                    "fault": fault,
                    "n": len(group),
                    "ledger_replay_matches_live": sum(
                        e["replay_matches_live"] for e in extras
                    ),
                    "strict_replay_raises": sum(
                        e["strict_replay"] == "error" for e in extras
                    ),
                    "lenient_replay_differs_from_live": sum(
                        e["lenient_replay"] == "mismatch" for e in extras
                    ),
                    "lenient_replay_reaches_reference_but_live_does_not": sum(
                        e["lenient_replay_reaches_reference"]
                        and not t["row"]["live_ok"]
                        for t, e in zip(group, extras)
                    ),
                    "handoff_with_order_reference": sum(
                        t["row"]["handoff"] for t in group
                    ),
                    "handoff_any": sum(e["handoff_any"] for e in extras),
                    "hit_call_budget": sum(
                        t["row"]["calls"] >= t["budget"] for t in group
                    ),
                    "ended_other_than_user_stop": sum(
                        e["termination"] != "user_stop" for e in extras
                    ),
                    "mean_elapsed_s": round(mean(e["elapsed_s"] for e in extras), 1),
                }
            )
    return table


def main(name: str) -> None:
    run, out = Path("runs") / name, Path("results") / name
    if not (run / "runs.csv").exists():
        sys.exit(f"{run} has no complete grid yet; finish the run first.")
    budget = json.loads((run / "settings.json").read_text())["budget"]
    traces = [{**t, "budget": budget} for t in load_traces(run)]
    rows = kit_scorer.rows_from_csv(run / "runs.csv")
    summary, paired = kit_scorer.analyze(rows)

    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(run / "runs.csv", out / "runs.csv")
    shutil.copy(run / "settings.json", out / "settings.json")
    kit_scorer.save(out / "summary.csv", summary)
    kit_scorer.save(out / "paired.csv", paired)
    kit_scorer.save(out / "primary.csv", kit_scorer.primary(rows))
    kit_scorer.save(out / "checks.csv", checks(traces))
    with (out / "episodes.jsonl").open("w") as f:
        for t in traces:
            episode = {**t["row"], **t["extra"], "ledger": t["ledger"]}
            f.write(json.dumps(episode) + "\n")
    infra = run / "infra.jsonl"
    retries = len(infra.read_text().splitlines()) if infra.exists() else 0
    print(f"{len(rows)} episodes, {retries} provider-failure retries -> {out}")
    with (out / "summary.csv").open() as f:
        for line in csv.reader(f):
            print(" | ".join(cell[:7] for cell in line))


if __name__ == "__main__":
    main(sys.argv[1])
