"""Fault and recovery-policy controller at the tool boundary of one episode.

Sits between the agent and a tau2 Environment. It injects the assigned fault at
the first target write the tool would accept, applies one recovery policy to
what the agent sees, and keeps a private ledger of what actually ran. The agent
never sees the fault condition or the ledger.
"""

import json
from copy import deepcopy

from tau2.data_model.message import ToolCall, ToolMessage
from tau2.environment.toolkit import ToolType

from recovery_study.tasks import ORDER_WRITES

FAULTS = ("clean", "pre", "post", "outage")
POLICIES = ("agent_only", "retry_once", "read_first", "verify_or_escalate")
TIMEOUT = "Error: request timed out; no response was received from the service."
UNVERIFIED = (
    "Error: request timed out and the outcome could not be verified. "
    "The order may or may not have been changed."
)
OVER_BUDGET = "Error: tool call limit for this conversation reached."
STATUS_READ = "get_order_details"
TRANSFER = "transfer_to_human_agents"
DEFAULT_BUDGET = 20  # tool calls per episode, automatic ones included


class Controller:
    def __init__(self, env, fault, policy, target, budget=DEFAULT_BUDGET):
        if fault not in FAULTS or policy not in POLICIES:
            raise ValueError(f"Unknown fault or policy: {fault}, {policy}")
        self.env = env
        self.fault = fault
        self.policy = policy
        self.target = target
        self.order_id = target.arguments["order_id"]
        self.budget = budget
        self.exposed = False  # the fault reached a write the tool would accept
        self.calls = 0
        self.ledger = []
        self._outage = False
        self._real = env.get_response

    def handle(self, call: ToolCall) -> ToolMessage:
        """Drop-in for Environment.get_response: what the agent sees for this call."""
        if call.requestor != "assistant":
            return self._real(call)
        reply = self._attempt(call)
        timed_out_write = reply.content == TIMEOUT and call.name in ORDER_WRITES
        if self.policy == "agent_only" or not timed_out_write:
            return reply
        if self.policy == "retry_once":
            return self._attempt(call, automatic=True)
        return self._verify(call)

    def _verify(self, call: ToolCall) -> ToolMessage:
        """read_first and verify_or_escalate: check the order before any repeat."""
        state, read = self._read_status(call)
        if state == "absent":
            retry = self._attempt(call, automatic=True)
            if retry.content != TIMEOUT:
                return retry
            state, read = self._read_status(call)  # one fresh check after a retry
        if state == "done":
            return read
        if self.policy == "read_first":
            return self._error(call, UNVERIFIED)
        reference = f"op-{len(self.ledger)}"
        summary = (
            f"{reference}: {call.name} on order {call.arguments.get('order_id')} "
            "timed out and its outcome could not be verified."
        )
        transfer = self._attempt(
            self._auto_call(call, TRANSFER, summary=summary), automatic=True
        )
        if transfer.error:  # e.g. the call budget ran out: do not claim a handoff
            return self._error(call, UNVERIFIED)
        handed_off = f" The case has been transferred to a human agent ({reference})."
        return self._error(call, UNVERIFIED + handed_off)

    def _read_status(self, call: ToolCall) -> tuple[str, ToolMessage]:
        """'done', 'absent' or 'unknown' for the write, from a fresh order read."""
        order_id = call.arguments.get("order_id")
        read = self._attempt(
            self._auto_call(call, STATUS_READ, order_id=order_id), automatic=True
        )
        if read.error:
            return "unknown", read
        before, after = ORDER_WRITES[call.name]
        status = json.loads(read.content).get("status")
        return {after: "done", before: "absent"}.get(status, "unknown"), read

    def _attempt(self, call: ToolCall, automatic: bool = False) -> ToolMessage:
        """One charged call at the tool boundary, logged with whether it committed."""
        if self.calls >= self.budget:
            return self._error(call, OVER_BUDGET)
        self.calls += 1
        before = self.env.get_db_hash()
        visible = self._run(call)
        self.ledger.append(
            {
                "n": len(self.ledger),
                "call_id": call.id,
                "tool": call.name,
                "arguments": call.arguments,
                "automatic": automatic,
                "visible_error": bool(visible.error),
                "visible": str(visible.content)[:300],
                "committed": self.env.get_db_hash() != before,
            }
        )
        return visible

    def _run(self, call: ToolCall) -> ToolMessage:
        if self._outage and self._blocked_by_outage(call):
            return self._error(call, TIMEOUT)
        is_target = (
            call.name == self.target.name
            and call.arguments.get("order_id") == self.order_id
        )
        if self.fault == "clean" or self.exposed or not is_target:
            return self._real(call)
        saved_db = deepcopy(self.env.tools.db)
        real = self._real(call)
        if real.error:  # the tool rejected it, so this is not the write to fault
            return real
        self.exposed = True
        if self.fault != "post":  # pre and outage: nothing was applied
            self.env.tools.db = saved_db
            self._outage = self.fault == "outage"
        return self._error(call, TIMEOUT)

    def _blocked_by_outage(self, call: ToolCall) -> bool:
        tools = self.env.tools
        is_write = (
            tools.has_tool(call.name) and tools.tool_type(call.name) == ToolType.WRITE
        )
        return is_write or call.name == STATUS_READ

    @staticmethod
    def _auto_call(call: ToolCall, name: str, **arguments) -> ToolCall:
        return ToolCall(
            id=call.id, name=name, arguments=arguments, requestor="assistant"
        )

    @staticmethod
    def _error(call: ToolCall, content: str) -> ToolMessage:
        return ToolMessage(
            id=call.id,
            role="tool",
            content=content,
            requestor=call.requestor,
            error=True,
        )
