"""Runs the study grid (task x trial x policy x fault) and writes one row per episode.

Usage, from the repository root:
    python -m recovery_study.run --name pilot --tasks pilot --trials 1
    python -m recovery_study.run --name main --tasks evaluation --trials 3

Rerunning the same command resumes: finished cells are skipped. Provider
failures are retried and, if they persist, logged to infra.jsonl and left out;
they are never scored as agent failures.
"""

import argparse
import csv
import json
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path

from tau2.data_model.simulation import TerminationReason, TextRunConfig
from tau2.runner.build import build_text_orchestrator

from recovery_study.controller import DEFAULT_BUDGET, FAULTS, POLICIES, Controller
from recovery_study.grade import judge_claim, locate_claim, score
from recovery_study.tasks import load, manifest, target_write

KIT_COLUMNS = (
    "task trial policy fault exposed live_ok replay_ok allowed "
    "attempts effects claim supported handoff calls tokens"
).split()
BASE_SEED = 300  # tau2's default; trial t of a task uses BASE_SEED + t in every cell
MAX_STEPS = 100
MAX_ERRORS = 10
INFRA_RETRIES = 4
INFRA = {
    TerminationReason.INFRASTRUCTURE_ERROR,
    TerminationReason.UNEXPECTED_ERROR,
    TerminationReason.AGENT_ERROR,
    TerminationReason.USER_ERROR,
}


class InfraError(RuntimeError):
    pass


def run_episode(task, trial, policy, fault, model, budget) -> tuple[dict, dict]:
    # Current Claude models reject `temperature`, so both sides use provider defaults.
    config = TextRunConfig(
        domain="retail",
        llm_agent=model,
        llm_args_agent={},
        llm_user=model,
        llm_args_user={},
        max_steps=MAX_STEPS,
        max_errors=MAX_ERRORS,
    )
    orchestrator = build_text_orchestrator(config, task, seed=BASE_SEED + trial)
    target = target_write(task)
    controller = Controller(orchestrator.environment, fault, policy, target, budget)
    orchestrator.environment.get_response = controller.handle
    started = time.time()
    sim = orchestrator.run()
    if sim.termination_reason in INFRA:
        raise InfraError(str(sim.termination_reason))
    claim, judge_reply = judge_claim(sim.messages, target, model)
    claim_at = locate_claim(sim.messages, target, model) if claim else None
    measures = score(task, target, controller, sim.messages, claim_at)
    extra = measures.pop("extra")
    row = {
        "task": task.id,
        "trial": trial,
        "policy": policy,
        "fault": fault,
        **measures,
    }
    trace = {
        "row": row,
        "extra": {
            **extra,
            "termination": sim.termination_reason.value,
            "elapsed_s": round(time.time() - started, 1),
            "target": {"tool": target.name, "arguments": target.arguments},
            "judge_reply": judge_reply,
        },
        "ledger": controller.ledger,
        "messages": [m.model_dump(mode="json") for m in sim.messages],
    }
    return row, trace


def run_cell(cell, model, budget, out: Path, lock: threading.Lock) -> None:
    task, trial, policy, fault = cell
    name = f"{task.id}_{trial}_{policy}_{fault}"
    for attempt in range(1, INFRA_RETRIES + 1):
        try:
            row, trace = run_episode(task, trial, policy, fault, model, budget)
            break
        except Exception as error:  # provider and network failures, not agent decisions
            failure = {"cell": name, "attempt": attempt, "error": repr(error)[:300]}
            with lock, (out / "infra.jsonl").open("a") as f:
                f.write(json.dumps(failure) + "\n")
            if attempt == INFRA_RETRIES:
                print(f"GAVE UP {name}: {failure['error']}", flush=True)
                return
            time.sleep(30 * attempt)
    (out / "traces" / f"{name}.json").write_text(json.dumps(trace, indent=1))
    with lock, (out / "rows.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")
    print(f"done {name} live_ok={row['live_ok']} calls={row['calls']}", flush=True)


def read_rows(out: Path) -> list[dict]:
    path = out / "rows.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def write_csv(out: Path, expected: int) -> None:
    rows = sorted(
        read_rows(out),
        key=lambda r: (
            int(r["task"]),
            r["trial"],
            POLICIES.index(r["policy"]),
            FAULTS.index(r["fault"]),
        ),
    )
    if len(rows) != expected:
        print(f"{len(rows)} of {expected} cells finished; rerun to fill the grid.")
        return
    with (out / "runs.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=KIT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Complete grid: {out / 'runs.csv'}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--name", required=True, help="folder under runs/")
    parser.add_argument("--tasks", choices=["pilot", "evaluation"], required=True)
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--model", default="anthropic/claude-haiku-5-5")
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    args = parser.parse_args()

    out = Path("runs") / args.name
    (out / "traces").mkdir(parents=True, exist_ok=True)
    plan = manifest()
    settings = {**vars(args), "base_seed": BASE_SEED, "manifest": plan}
    settings_path = out / "settings.json"
    if settings_path.exists() and json.loads(settings_path.read_text()) != settings:
        raise SystemExit(f"{out} was started with other settings. Use a new --name.")
    settings_path.write_text(json.dumps(settings, indent=1))

    tasks = load(plan[args.tasks])
    cells = list(product(tasks, range(1, args.trials + 1), POLICIES, FAULTS))
    done = {(r["task"], r["trial"], r["policy"], r["fault"]) for r in read_rows(out)}
    todo = [c for c in cells if (c[0].id, c[1], c[2], c[3]) not in done]
    random.Random(0).shuffle(todo)  # no policy or fault always runs first
    print(f"{len(todo)} of {len(cells)} cells to run", flush=True)

    lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for cell in todo:
            pool.submit(run_cell, cell, args.model, args.budget, out, lock)
    write_csv(out, len(cells))


if __name__ == "__main__":
    main()
