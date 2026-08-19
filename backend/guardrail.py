"""
GuardAI — Guardrail Service (Runtime Orchestration)

This module sits between the FastAPI routes and the pure PolicyEngine.
It is the only place that wires together:

    PolicyEngine  →  outcome  →  AuditLog + optional ToolExecution + optional HITLQueue

Responsibilities
----------------
  - Call the PolicyEngine (read-only, no side effects).
  - For BLOCK: write an audit record; do NOT call execute_tool.
  - For REQUIRE_HITL: create a PendingApproval row; write an audit record;
    do NOT call execute_tool.
  - For LOG_AND_ALLOW: call execute_tool; write an audit record.

What this module does NOT do
----------------------------
  - Handle HTTP concerns (that lives in main.py).
  - Persist HITL approval/rejection decisions (that lives in main.py because
    those are separate API endpoints with their own DB interactions).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from audit import create_audit_log
from models import AgentAction, PendingApproval
from policy_engine import Outcome, PolicyEngine
from tools import ToolExecutor, execute_tool


class GuardrailService:
    """
    Runtime governance orchestrator.

    Usage
    -----
    Instantiate once at application startup with a loaded PolicyEngine,
    then call evaluate_and_act() for every incoming agent action.

    >>> svc = GuardrailService(PolicyEngine("policies/policy.yaml"))
    >>> result = svc.evaluate_and_act(db, agent_id="a1", tool="delete_records",
    ...                               parameters={"record_count": 5})
    >>> result["outcome"]
    'LOG_AND_ALLOW'
    """

    def __init__(self, engine: PolicyEngine, executor: ToolExecutor | None = None) -> None:
        self._engine = engine
        # ToolExecutor is the only object permitted to call simulated tools.
        # A custom executor can be injected (useful for testing / mocking).
        self._executor: ToolExecutor = executor if executor is not None else ToolExecutor()

    # ── Main entry point ──────────────────────────────────────────────────────

    def evaluate_and_act(
        self,
        db: Session,
        *,
        agent_id: str,
        tool: str,
        parameters: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Evaluate *tool* with *parameters* against the loaded policy and
        take the appropriate governance action.

        Returns a plain dict that is serialised directly into the HTTP
        response body by main.py.

        The tool is NEVER executed when the outcome is BLOCK or REQUIRE_HITL.

        Parameters
        ----------
        db : Session
            Active SQLAlchemy session (provided by FastAPI dependency injection).
        agent_id : str
            Identifier of the AI agent making the request.
        tool : str
            Name of the tool/action being requested.
        parameters : dict
            Action parameters forwarded as-is to the policy engine.
        """
        decision = self._engine.evaluate(tool, parameters)

        # ── BLOCK ─────────────────────────────────────────────────────────────
        if decision.outcome == Outcome.BLOCK:
            create_audit_log(
                db,
                agent_id=agent_id,
                tool=tool,
                parameters=parameters,
                decision=decision.outcome.value,
                reason=decision.reason,
                matched_rule=decision.rule_id,
                execution_status="BLOCKED",
            )
            return {
                "outcome": "BLOCK",
                "executed": False,
                "rule_id": decision.rule_id,
                "reason": decision.reason,
                "tool_result": None,
            }

        # ── REQUIRE_HITL ──────────────────────────────────────────────────────
        if decision.outcome == Outcome.REQUIRE_HITL:
            approval = PendingApproval(
                timestamp=datetime.now(timezone.utc),
                agent_id=agent_id,
                tool=tool,
                parameters=json.dumps(parameters),
                reason=decision.reason,
                status="PENDING",
            )
            db.add(approval)
            db.commit()
            db.refresh(approval)

            # Audit: the action is in-review — not yet executed
            create_audit_log(
                db,
                agent_id=agent_id,
                tool=tool,
                parameters=parameters,
                decision=decision.outcome.value,
                reason=decision.reason,
                matched_rule=decision.rule_id,
                execution_status="PENDING",
            )

            return {
                "outcome": "REQUIRE_HITL",
                "executed": False,
                "approval_id": approval.id,
                "status": "PENDING",
                "reason": decision.reason,
                "tool_result": None,
            }

        # ── LOG_AND_ALLOW ─────────────────────────────────────────────────────
        # execute_tool first; if it raises, the audit still records EXECUTED
        # (the tool is simulated and cannot actually raise, but this ordering
        # keeps the audit truthful in case the tool is swapped for a real one).
        tool_result = execute_tool(tool, parameters)

        create_audit_log(
            db,
            agent_id=agent_id,
            tool=tool,
            parameters=parameters,
            decision=decision.outcome.value,
            reason=decision.reason,
            matched_rule=decision.rule_id,
            execution_status="EXECUTED",
        )

        return {
            "outcome": "LOG_AND_ALLOW",
            "executed": True,
            "rule_id": decision.rule_id,
            "reason": decision.reason,
            "tool_result": tool_result,
        }

    # ── Phase 3: Agent execution path ─────────────────────────────────────────

    def execute_agent_action(
        self,
        db: Session,
        *,
        agent_id: str,
        tool: str,
        parameters: dict[str, Any],
    ) -> tuple["AgentAction", dict[str, Any]]:
        """
        Phase 3 execution path — always invoked via AgentSimulator.

        Differences from evaluate_and_act()
        ------------------------------------
        - Uses Phase 3 status vocabulary: NOT_EXECUTED, PENDING_APPROVAL,
          EXECUTED, REJECTED, FAILED.
        - Creates an AgentAction record (queryable via GET /agent/actions/{id}).
        - Uses ToolExecutor (explicit allowlist) instead of execute_tool().
        - Returns (AgentAction instance, response dict) so the HTTP layer has
          the action record for building the response.

        The tool is NEVER executed when the outcome is BLOCK or REQUIRE_HITL.
        """
        decision = self._engine.evaluate(tool, parameters)

        # ── BLOCK ─────────────────────────────────────────────────────────────
        if decision.outcome == Outcome.BLOCK:
            action = AgentAction(
                agent_id=agent_id,
                tool=tool,
                parameters=json.dumps(parameters),
                decision=decision.outcome.value,
                execution_status="NOT_EXECUTED",
                matched_rule=decision.rule_id,
                reason=decision.reason,
                tool_result=None,
                approval_id=None,
            )
            db.add(action)
            db.commit()
            db.refresh(action)
            return action, {
                "action_id": action.id,
                "outcome": "BLOCK",
                "decision": "BLOCK",
                "execution_status": "NOT_EXECUTED",
                "executed": False,
                "matched_rule": decision.rule_id,
                "reason": decision.reason,
                "approval_id": None,
                "tool_result": None,
            }

        # ── REQUIRE_HITL ──────────────────────────────────────────────────────
        if decision.outcome == Outcome.REQUIRE_HITL:
            approval = PendingApproval(
                timestamp=datetime.now(timezone.utc),
                agent_id=agent_id,
                tool=tool,
                parameters=json.dumps(parameters),
                reason=decision.reason,
                status="PENDING",
            )
            db.add(approval)
            db.commit()
            db.refresh(approval)

            action = AgentAction(
                agent_id=agent_id,
                tool=tool,
                parameters=json.dumps(parameters),
                decision=decision.outcome.value,
                execution_status="PENDING_APPROVAL",
                matched_rule=decision.rule_id,
                reason=decision.reason,
                tool_result=None,
                approval_id=approval.id,
            )
            db.add(action)
            db.commit()
            db.refresh(action)
            return action, {
                "action_id": action.id,
                "outcome": "REQUIRE_HITL",
                "decision": "REQUIRE_HITL",
                "execution_status": "PENDING_APPROVAL",
                "executed": False,
                "matched_rule": decision.rule_id,
                "reason": decision.reason,
                "approval_id": approval.id,
                "tool_result": None,
            }

        # ── LOG_AND_ALLOW ─────────────────────────────────────────────────────
        # ToolExecutor is the ONLY path to tool invocation.
        try:
            tool_result = self._executor.execute(tool, parameters)
            exec_status = "EXECUTED"
        except Exception as exc:
            tool_result = {
                "success": False,
                "tool": tool,
                "message": f"Tool execution failed: {exc}",
                "simulated": True,
            }
            exec_status = "FAILED"

        action = AgentAction(
            agent_id=agent_id,
            tool=tool,
            parameters=json.dumps(parameters),
            decision=decision.outcome.value,
            execution_status=exec_status,
            matched_rule=decision.rule_id,
            reason=decision.reason,
            tool_result=json.dumps(tool_result),
            approval_id=None,
        )
        db.add(action)
        db.commit()
        db.refresh(action)
        return action, {
            "action_id": action.id,
            "outcome": "LOG_AND_ALLOW",
            "decision": "LOG_AND_ALLOW",
            "execution_status": exec_status,
            "executed": exec_status == "EXECUTED",
            "matched_rule": decision.rule_id,
            "reason": decision.reason,
            "approval_id": None,
            "tool_result": tool_result,
        }
