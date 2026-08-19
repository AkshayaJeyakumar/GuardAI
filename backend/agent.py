"""
GuardAI — Agent Simulator (Phase 3)

AgentSimulator is the client-side representation of an AI agent.
It is the ONLY way for an agent to request a tool call — and it does so
exclusively by routing through GuardrailService.

Architecture enforced here:

    AgentSimulator.request_action()
            │
            ▼  (always, no bypass possible)
    GuardrailService.execute_agent_action()
            │
            ▼
    PolicyEngine.evaluate()
            │
            ├── BLOCK        → AgentAction(NOT_EXECUTED)
            ├── REQUIRE_HITL → AgentAction(PENDING_APPROVAL)
            └── LOG_AND_ALLOW → ToolExecutor.execute() → AgentAction(EXECUTED)

What AgentSimulator does NOT do
--------------------------------
- It never imports or calls ToolExecutor directly.
- It never calls PolicyEngine directly.
- It has no knowledge of SQLite / audit logs / pending approvals.
- It cannot be bypassed without going through GuardrailService first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from guardrail import GuardrailService
    from models import AgentAction


class AgentSimulator:
    """
    Simulated AI agent — requests tool calls through the guardrail layer.

    The guardrail boundary is *architecturally* enforced: ``request_action``
    delegates 100 % of decision-making and tool execution to
    ``GuardrailService.execute_agent_action()``.  The agent never receives a
    reference to ``ToolExecutor`` and therefore cannot invoke tools directly.

    Parameters
    ----------
    guardrail : GuardrailService
        The runtime governance service.  Must be fully initialised (policy
        loaded) before the simulator is constructed.

    Usage
    -----
    >>> agent = AgentSimulator(guardrail_service)
    >>> action, result = agent.request_action(
    ...     db, agent_id="agent-001", tool="delete_records",
    ...     parameters={"record_count": 5}
    ... )
    >>> result["execution_status"]
    'EXECUTED'
    """

    def __init__(self, guardrail: "GuardrailService") -> None:
        # The agent only knows about the guardrail — never about tools directly.
        self._guardrail = guardrail

    # ── Public interface ───────────────────────────────────────────────────────

    def request_action(
        self,
        db: Session,
        *,
        agent_id: str,
        tool: str,
        parameters: dict[str, Any],
    ) -> tuple["AgentAction", dict[str, Any]]:
        """
        Request execution of *tool* with *parameters*.

        This method is the sole entry point for agent tool requests.
        It unconditionally delegates to the guardrail service — there is no
        code path that skips policy evaluation.

        Parameters
        ----------
        db : Session
            Active SQLAlchemy session (provided by FastAPI DI).
        agent_id : str
            Identifier of the requesting agent (used in audit records).
        tool : str
            Name of the tool to invoke.  Must be in the ToolExecutor allowlist
            for LOG_AND_ALLOW actions; otherwise the guardrail handles it.
        parameters : dict
            Tool parameters forwarded to the policy engine for evaluation.

        Returns
        -------
        (AgentAction, dict)
            The persisted action record and a serialisable response dict.
        """
        # This is the ONLY call in this method — the guardrail is mandatory.
        return self._guardrail.execute_agent_action(
            db,
            agent_id=agent_id,
            tool=tool,
            parameters=parameters,
        )
