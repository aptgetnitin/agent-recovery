"""Re-derives claim position, support and replay checks for a finished run.

Usage, from the repository root:
    python -m recovery_study.regrade main

Works from the saved traces; no conversation is rerun. It was needed once, for
the runs made before "supported" required the evidence to come before the
claim. The judge's original yes/no verdict on each conversation is kept.
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from tau2.data_model.message import AssistantMessage, ToolMessage, UserMessage

from recovery_study import grade
from recovery_study.run import read_rows, write_csv
from recovery_study.tasks import load

MESSAGE_TYPES = {
    "assistant": AssistantMessage,
    "tool": ToolMessage,
    "user": UserMessage,
}


def regrade(path: Path, gold: dict[str, str], model: str) -> dict:
    trace = json.loads(path.read_text())
    row, extra = trace["row"], trace["extra"]
    if not extra["replay_matches_live"]:
        raise ValueError(f"{path.name}: ledger replay never matched the live state")
    messages = [
        MESSAGE_TYPES[m["role"]].model_validate(m)
        for m in trace["messages"]
        if m["role"] in MESSAGE_TYPES
    ]
    target = SimpleNamespace(
        name=extra["target"]["tool"], arguments=extra["target"]["arguments"]
    )
    if "claim_at" not in extra:  # a rerun of this script does not ask the judge again
        extra["claim_at"] = (
            grade.locate_claim(messages, target, model) if row["claim"] else None
        )
    row["supported"] = grade.supported_claim(messages, target, extra["claim_at"])
    live = grade.ledger_replay_hash(
        trace["ledger"]
    )  # equals the live state, checked above
    extra.update(grade.replay_checks(messages, live, gold[row["task"]]))
    extra.pop("stock_replay", None)
    path.write_text(json.dumps(trace, indent=1))
    return row


def main(name: str) -> None:
    run = Path("runs") / name
    settings = json.loads((run / "settings.json").read_text())
    before = {
        (r["task"], r["trial"], r["policy"], r["fault"]): r["supported"]
        for r in read_rows(run)
    }
    gold = {t.id: grade.gold_hash(t) for t in load(sorted({k[0] for k in before}))}
    paths = sorted(run.glob("traces/*.json"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(lambda p: regrade(p, gold, settings["model"]), paths))
    (run / "rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    write_csv(run, len(rows))
    changed = [
        r
        for r in rows
        if before[r["task"], r["trial"], r["policy"], r["fault"]] != r["supported"]
    ]
    print(f"{len(rows)} conversations regraded; 'supported' changed in {len(changed)}")
    for r in changed:
        print("  now unsupported:", r["task"], r["trial"], r["policy"], r["fault"])


if __name__ == "__main__":
    main(sys.argv[1])
