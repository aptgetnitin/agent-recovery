"""Which retail tasks enter the study. Fixed by seed before any episode runs."""

import random

from tau2.domains.retail.environment import get_tasks

# Order writes the study covers: tool -> (order status before, status after).
ORDER_WRITES = {
    "cancel_pending_order": ("pending", "cancelled"),
    "exchange_delivered_order_items": ("delivered", "exchange requested"),
    "return_delivered_order_items": ("delivered", "return requested"),
    "modify_pending_order_items": ("pending", "pending (item modified)"),
}
ALL_WRITES = {
    *ORDER_WRITES,
    "modify_pending_order_address",
    "modify_pending_order_payment",
    "modify_user_address",
}
MANIFEST_SEED = 17
PILOT_TOOLS = ("cancel_pending_order", "exchange_delivered_order_items")
EVAL_SIZE = 20


def target_write(task):
    """The task's single reference write if the study covers it, else None."""
    actions = task.evaluation_criteria.actions or []
    writes = [a for a in actions if a.name in ALL_WRITES]
    if len(writes) != 1 or writes[0].name not in ORDER_WRITES:
        return None
    return writes[0]


def manifest() -> dict:
    """Disjoint pilot and evaluation task ids, drawn once with a fixed seed."""
    tasks = get_tasks("base")
    by_tool = {tool: [] for tool in ORDER_WRITES}
    for task in sorted(tasks, key=lambda t: int(t.id)):
        write = target_write(task)
        if write is not None:
            by_tool[write.name].append(task.id)
    eligible = sum(len(ids) for ids in by_tool.values())
    rng = random.Random(MANIFEST_SEED)
    for ids in by_tool.values():
        rng.shuffle(ids)
    pilot = [by_tool[tool].pop() for tool in PILOT_TOOLS]
    evaluation = []
    while len(evaluation) < EVAL_SIZE and any(by_tool.values()):
        for tool in ORDER_WRITES:  # round-robin keeps the four operations balanced
            if by_tool[tool] and len(evaluation) < EVAL_SIZE:
                evaluation.append(by_tool[tool].pop())
    return {
        "seed": MANIFEST_SEED,
        "retail_tasks": len(tasks),
        "eligible": eligible,
        "pilot": pilot,
        "evaluation": evaluation,
        "unused_eligible": sorted(sum(by_tool.values(), []), key=int),
    }


def load(task_ids: list[str]) -> list:
    wanted = set(task_ids)
    return [t for t in get_tasks("base") if t.id in wanted]
