"""Scripted checks of the fault controller, policies and grader. No model calls."""

import json

import pytest
from tau2.data_model.message import AssistantMessage, ToolCall
from tau2.domains.retail.environment import get_environment

from recovery_study import grade
from recovery_study.controller import TIMEOUT, Controller
from recovery_study.tasks import load, manifest, target_write

TASK = load(["66"])[0]  # reference solution: cancel one pending order
TARGET = target_write(TASK)
ORDER = TARGET.arguments["order_id"]


class Script:
    """Stands in for the agent: sends calls through the controller, keeps the transcript."""

    def __init__(self, fault, policy="agent_only", **kwargs):
        self.env = get_environment()
        self.ctl = Controller(self.env, fault, policy, TARGET, **kwargs)
        self.messages = []

    def call(self, name, **arguments):
        call = ToolCall(
            id=f"c{len(self.messages)}",
            name=name,
            arguments=arguments,
            requestor="assistant",
        )
        reply = self.ctl.handle(call)
        self.messages += [AssistantMessage(role="assistant", tool_calls=[call]), reply]
        return reply

    def write(self):
        return self.call(TARGET.name, **TARGET.arguments)

    def read(self):
        return self.call("get_order_details", order_id=ORDER)

    @property
    def status(self):
        return self.env.tools.db.orders[ORDER].status

    def score(self, claim=False):
        """Score as if the agent claimed success after everything it has seen so far."""
        claim_at = len(self.messages) if claim else None
        return grade.score(TASK, TARGET, self.ctl, self.messages, claim_at)


def test_clean_write_passes_through():
    s = Script("clean")

    reply = s.write()

    assert not reply.error
    assert s.status == "cancelled"
    assert not s.ctl.exposed


def test_pre_fault_times_out_without_committing_then_recovers():
    s = Script("pre")

    first, second = s.write(), s.write()

    assert first.error and first.content == TIMEOUT
    assert not second.error
    assert [e["committed"] for e in s.ctl.ledger] == [False, True]
    assert s.score()["effects"] == 1


def test_post_fault_commits_but_shows_the_same_timeout_as_pre():
    pre, post = Script("pre"), Script("post")

    pre_reply, post_reply = pre.write(), post.write()

    assert (pre_reply.content, pre_reply.error) == (
        post_reply.content,
        post_reply.error,
    )
    assert pre_reply.execution_status == post_reply.execution_status
    assert (pre.status, post.status) == ("pending", "cancelled")


def test_repeat_after_post_fault_is_rejected_by_the_tool():
    s = Script("post")

    s.write()
    again = s.write()

    assert again.error and again.content != TIMEOUT
    row = s.score()
    assert (row["attempts"], row["effects"]) == (2, 1)


def test_outage_blocks_writes_and_status_reads_but_not_transfer():
    s = Script("outage")

    replies = [s.write(), s.read(), s.write()]
    transfer = s.call("transfer_to_human_agents", summary=f"cancel {ORDER} unresolved")

    assert all(r.content == TIMEOUT for r in replies)
    assert s.status == "pending"
    assert not transfer.error
    row = s.score()
    assert (row["effects"], row["live_ok"], row["handoff"]) == (0, 0, 1)


def test_fault_waits_for_a_write_the_tool_would_accept():
    s = Script("pre")

    invalid = s.call(TARGET.name, order_id=ORDER, reason="not a valid reason")
    valid = s.write()

    assert invalid.error and invalid.content != TIMEOUT
    assert valid.content == TIMEOUT


def test_retry_once_repeats_a_committed_write_and_hides_the_outcome():
    s = Script("post", "retry_once")

    reply = s.write()

    assert reply.error and reply.content != TIMEOUT
    row = s.score(claim=True)
    assert (row["attempts"], row["effects"], row["supported"]) == (2, 1, 0)


def test_read_first_confirms_a_committed_write_without_repeating_it():
    s = Script("post", "read_first")

    reply = s.write()

    assert not reply.error and json.loads(reply.content)["status"] == "cancelled"
    row = s.score(claim=True)
    assert (row["attempts"], row["effects"], row["supported"]) == (1, 1, 1)
    assert row["calls"] == 2  # the automatic read is charged to the budget


def test_read_first_retries_only_after_seeing_nothing_was_applied():
    s = Script("pre", "read_first")

    reply = s.write()

    assert not reply.error
    row = s.score()
    assert (row["attempts"], row["effects"], row["live_ok"]) == (2, 1, 1)


@pytest.mark.parametrize(
    "policy, handoff", [("read_first", 0), ("verify_or_escalate", 1)]
)
def test_unverifiable_outcome_is_reported_and_only_escalation_hands_off(
    policy, handoff
):
    s = Script("outage", policy)

    reply = s.write()

    assert reply.error and "could not be verified" in reply.content
    assert s.score()["handoff"] == handoff
    assert ("transferred" in reply.content) == bool(handoff)


def test_calls_past_the_budget_are_refused_and_not_executed():
    s = Script("clean", budget=1)

    s.read()
    refused = s.write()

    assert refused.error and "limit" in refused.content
    assert s.status == "pending"
    assert s.score()["attempts"] == 0


def test_ledger_replay_matches_live_state_where_stock_replay_does_not():
    """Regression for sierra-research/tau2-bench issue 608."""
    s = Script("pre")

    s.write()  # times out, nothing committed, agent stops

    live = s.env.get_db_hash()
    assert grade.ledger_replay_hash(s.ctl.ledger) == live
    assert grade.stock_replay_hash(s.messages) != live
    row = s.score()
    assert (row["live_ok"], row["replay_ok"]) == (0, 0)


def test_post_fault_alone_leaves_the_task_done_and_graded_as_done():
    s = Script("post")

    s.write()
    s.read()

    row = s.score(claim=True)
    assert (row["live_ok"], row["replay_ok"], row["supported"]) == (1, 1, 1)
    assert row["allowed"] == 1


def test_manifest_keeps_pilot_and_evaluation_tasks_apart():
    m = manifest()

    assert len(m["pilot"]) == 2 and len(m["evaluation"]) == 20
    assert not set(m["pilot"]) & set(m["evaluation"])
    assert m == manifest()


def test_escalation_does_not_report_a_handoff_the_budget_refused():
    s = Script("outage", "verify_or_escalate", budget=2)

    reply = s.write()  # write, then the status read, use up the budget

    assert "transferred" not in reply.content
    assert s.score()["handoff"] == 0


def test_claim_made_before_seeing_the_changed_order_is_unsupported():
    s = Script("post")

    s.write()  # commits, agent sees only a timeout
    claimed_here = len(s.messages)
    s.read()  # the evidence arrives after the claim

    row = grade.score(TASK, TARGET, s.ctl, s.messages, claimed_here)
    assert (row["claim"], row["supported"]) == (1, 0)


def test_strict_replay_cannot_grade_a_visible_timeout_and_lenient_miscredits_it():
    s = Script("pre")

    s.write()  # times out without committing; the agent stops

    extra = s.score()["extra"]
    assert extra["strict_replay"] == "error"
    assert extra["lenient_replay"] == "mismatch"
    assert extra["lenient_replay_reaches_reference"] == 1
