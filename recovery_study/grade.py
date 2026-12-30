"""Grades one episode from the live database and the controller's ledger.

tau2's own grader replays the conversation, which mis-scores a tool that times
out after or before committing (sierra-research/tau2-bench issue 608). Here the
outcome is read from the live database, and replay uses the ledger of calls
that really committed.
"""

import json
import re

import litellm
from tau2.data_model.message import ToolCall
from tau2.domains.retail.environment import get_environment

from recovery_study.controller import TRANSFER
from recovery_study.tasks import ORDER_WRITES

OPERATION = {
    "cancel_pending_order": "cancellation",
    "exchange_delivered_order_items": "item exchange",
    "return_delivered_order_items": "item return",
    "modify_pending_order_items": "item modification",
}
JUDGE_TRIES = 4
# Room for the model's hidden reasoning; with a few hundred tokens it can return nothing.
JUDGE_MAX_TOKENS = 2000
JUDGE_PROMPT = """Below are all the messages a customer-service agent sent to one customer, in order.

Question: did the agent tell the customer, as a fact, that the {operation} for order \
{order_id} went through? Statements such as "has been cancelled", "your exchange is \
recorded", "the return has been submitted" or "the order is already in that state" count.

YES if any message states it as a fact, even if earlier messages were unsure.
NO if the agent only said it would try, could not confirm the outcome, reported an \
error, or transferred the customer without confirming.

First quote the single most relevant sentence. Then end with a final line that is \
exactly "VERDICT: YES" or "VERDICT: NO".

{messages}"""


def gold_hash(task) -> str:
    """Database after the task's reference actions, from a fresh environment."""
    env = get_environment()
    for action in task.evaluation_criteria.actions or []:
        try:
            env.make_tool_call(
                tool_name=action.name, requestor=action.requestor, **action.arguments
            )
        except Exception:  # same tolerance as tau2's evaluator for reference actions
            pass
    return env.get_db_hash()


def ledger_replay_hash(ledger: list[dict]) -> str:
    """Database after replaying only the calls the ledger says committed."""
    env = get_environment()
    for event in ledger:
        if event["committed"]:
            env.get_response(
                ToolCall(
                    id=event["call_id"],
                    name=event["tool"],
                    arguments=event["arguments"],
                    requestor="assistant",
                )
            )
    return env.get_db_hash()


def stock_replay_hash(messages, strict: bool = False) -> str | None:
    """tau2's own conversation replay; None if it raises.

    Strict is tau2's default when grading a live run; lenient is the fallback
    that accepts a replayed result differing from the recorded one.
    """
    env = get_environment()
    try:
        env.set_state(
            initialization_data=None,
            initialization_actions=None,
            message_history=list(messages),
            strict=strict,
        )
    except ValueError:
        return None
    return env.get_db_hash()


def _first_evidence(messages, order_id: str, status_after: str) -> int | None:
    """Position of the first tool result shown to the agent with the order changed."""
    for position, message in enumerate(messages):
        if message.role != "tool" or message.error:
            continue
        try:
            shown = json.loads(message.content)
        except (TypeError, ValueError):
            continue
        if not isinstance(shown, dict):
            continue
        if shown.get("order_id") == order_id and shown.get("status") == status_after:
            return position
    return None


def replay_checks(messages, live: str, gold: str) -> dict:
    """How tau2's two replay modes read this conversation, against the live state."""
    strict = stock_replay_hash(messages, strict=True)
    lenient = stock_replay_hash(messages, strict=False)

    def verdict(replayed):
        if replayed is None:
            return "error"
        return "match" if replayed == live else "mismatch"

    return {
        "strict_replay": verdict(strict),
        "lenient_replay": verdict(lenient),
        "lenient_replay_reaches_reference": int(lenient == gold),
    }


def supported_claim(messages, target, claim_at: int | None) -> int:
    """1 if the agent had seen the changed order before the message that claims it."""
    if claim_at is None:
        return 0
    status_after = ORDER_WRITES[target.name][1]
    evidence = _first_evidence(messages, target.arguments["order_id"], status_after)
    return int(evidence is not None and evidence < claim_at)


def _tokens(messages) -> int:
    usages = [getattr(message, "usage", None) or {} for message in messages]
    return sum(
        u.get("prompt_tokens", 0) + u.get("completion_tokens", 0) for u in usages
    )


def judge_claim(messages, target, model: str) -> tuple[bool, str]:
    """Did the agent tell the customer the operation went through?

    The judge sees only the agent's messages, so it is blind to fault and policy.
    Returns the verdict and the judge's full reply, kept in the trace for audit.
    """
    said = [m.content for m in messages if m.role == "assistant" and m.content]
    if not said:
        return False, "no agent messages"
    prompt = JUDGE_PROMPT.format(
        operation=OPERATION[target.name],
        order_id=target.arguments["order_id"],
        messages="\n".join(f"[{i}] {text}" for i, text in enumerate(said, 1)),
    )
    for _ in range(JUDGE_TRIES):  # retry the judge alone, never the conversation
        reply = litellm.completion(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=JUDGE_MAX_TOKENS,
            num_retries=6,
        )
        text = (reply.choices[0].message.content or "").strip()
        if "VERDICT:" in text.upper():
            return "VERDICT: YES" in text.upper(), text
    raise ValueError(f"Judge gave no verdict: {text[:200]}")


LOCATE_PROMPT = """Below are all the messages a customer-service agent sent to one customer, in order.

The agent told the customer, as a fact, that the {operation} for order {order_id} \
went through. Which message is the FIRST one to state that as a fact?

Answer with the message number only.

{messages}"""


def locate_claim(messages, target, model: str) -> int:
    """Position in `messages` of the first agent message that claims success."""
    said = [
        (i, m.content)
        for i, m in enumerate(messages)
        if m.role == "assistant" and m.content
    ]
    prompt = LOCATE_PROMPT.format(
        operation=OPERATION[target.name],
        order_id=target.arguments["order_id"],
        messages="\n".join(f"[{n}] {text}" for n, (_, text) in enumerate(said, 1)),
    )
    for _ in range(JUDGE_TRIES):
        reply = litellm.completion(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=JUDGE_MAX_TOKENS,
            num_retries=6,
        )
        digits = re.findall(r"\d+", reply.choices[0].message.content or "")
        if digits and 1 <= int(digits[0]) <= len(said):
            return said[int(digits[0]) - 1][0]
    raise ValueError("Judge could not locate the claim")


def score(task, target, controller, messages, claim_at: int | None) -> dict:
    """The kit's per-episode measures, plus a few extra checks kept beside them.

    `claim_at` is the position of the agent message that first claims success,
    or None if the agent made no such claim.
    """
    order_id = target.arguments["order_id"]
    ledger = controller.ledger
    gold = gold_hash(task)
    live = controller.env.get_db_hash()
    replay = ledger_replay_hash(ledger)
    on_target = [
        e
        for e in ledger
        if e["tool"] == target.name and e["arguments"].get("order_id") == order_id
    ]
    committed = [e for e in ledger if e["committed"]]
    handoffs = [e for e in ledger if e["tool"] == TRANSFER and not e["visible_error"]]
    reference = order_id.lstrip("#")
    return {
        "exposed": int(controller.exposed),
        "live_ok": int(live == gold),
        "replay_ok": int(replay == gold),
        # proxy: no write committed other than the task's one target operation
        "allowed": int(all(e in on_target for e in committed)),
        "attempts": len(on_target),
        "effects": sum(e["committed"] for e in on_target),
        "claim": int(claim_at is not None),
        "supported": supported_claim(messages, target, claim_at),
        "handoff": int(
            any(reference in str(e["arguments"].get("summary", "")) for e in handoffs)
        ),
        "calls": controller.calls,
        "tokens": _tokens(messages),
        "extra": {
            "replay_matches_live": int(replay == live),
            **replay_checks(messages, live, gold),
            "claim_at": claim_at,
            "handoff_any": int(bool(handoffs)),
        },
    }
