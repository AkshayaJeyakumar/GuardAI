"""
GuardAI — ORM Models

Three tables:

  audit_logs
      A complete, append-only record of every policy decision ever made.
      Written for BLOCK, REQUIRE_HITL, and LOG_AND_ALLOW outcomes.

  pending_approvals
      The HITL queue. Rows start as PENDING and transition to APPROVED or
      REJECTED by a human reviewer via the /api/v1/approvals/* endpoints.

  agent_actions
      Phase 3/5: per-request tracking for the /api/v1/agent/actions and
      /api/v1/agent/chat endpoints.
      Uses the canonical Phase 3 execution_status vocabulary:
        NOT_EXECUTED     — BLOCK outcome; tool never ran.
        PENDING_APPROVAL — REQUIRE_HITL; awaiting human review.
        EXECUTED         — Tool ran successfully (ALLOW or post-approval).
        REJECTED         — HITL rejected; tool never ran.
        FAILED           — Tool raised an unexpected exception.
      Phase 5 adds three nullable LLM-trace columns:
        user_message     — Raw natural language message from the user.
        proposed_action  — JSON of the LLM’s structured action proposal.
        model_name       — LLM model used (e.g. ‘gpt-4o-mini’ or ‘mock’).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


# ── AuditLog ───────────────────────────────────────────────────────────────────

class AuditLog(Base):
    """
    Append-only audit record created for every policy evaluation.

    execution_status values:
      BLOCKED                  — BLOCK outcome; tool was not run.
      PENDING                  — REQUIRE_HITL outcome; awaiting human review.
      EXECUTED                 — LOG_AND_ALLOW outcome; tool ran successfully.
      EXECUTED_AFTER_APPROVAL  — HITL was approved; tool ran.
      REJECTED                 — HITL was rejected; tool was not run.
    """

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    tool: Mapped[str] = mapped_column(String(255), nullable=False)
    parameters: Mapped[str] = mapped_column(Text, nullable=False)   # JSON string
    decision: Mapped[str] = mapped_column(String(50), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    matched_rule: Mapped[str | None] = mapped_column(String(255), nullable=True)
    execution_status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # tool_result stores the JSON-serialised result returned by the tool;
    # None when the tool was not executed (BLOCK / HITL pending).
    tool_result: Mapped[str | None] = mapped_column(Text, nullable=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "agent_id": self.agent_id,
            "tool": self.tool,
            "parameters": json.loads(self.parameters) if self.parameters else {},
            "decision": self.decision,
            "reason": self.reason,
            "matched_rule": self.matched_rule,
            "execution_status": self.execution_status,
            "tool_result": json.loads(self.tool_result) if self.tool_result else None,
        }

    def __repr__(self) -> str:
        return (
            f"<AuditLog id={self.id} tool={self.tool!r} "
            f"decision={self.decision!r} status={self.execution_status!r}>"
        )


# ── PendingApproval ────────────────────────────────────────────────────────────

class PendingApproval(Base):
    """
    HITL queue entry — created whenever a policy evaluation returns REQUIRE_HITL.

    Lifecycle:
      PENDING  →  APPROVED  (human approves; tool executes)
      PENDING  →  REJECTED  (human rejects; tool does not execute)

    Transitions are one-way: once APPROVED or REJECTED, the record is final.
    """

    __tablename__ = "pending_approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    tool: Mapped[str] = mapped_column(String(255), nullable=False)
    parameters: Mapped[str] = mapped_column(Text, nullable=False)   # JSON string
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="PENDING"
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "agent_id": self.agent_id,
            "tool": self.tool,
            "parameters": json.loads(self.parameters) if self.parameters else {},
            "reason": self.reason,
            "status": self.status,
            "reviewed_at": self.reviewed_at.isoformat() if self.reviewed_at else None,
        }

    def __repr__(self) -> str:
        return (
            f"<PendingApproval id={self.id} tool={self.tool!r} "
            f"status={self.status!r}>"
        )


# ── AgentAction ───────────────────────────────────────────────────────────────

class AgentAction(Base):
    """
    Phase 3: records every action routed through AgentSimulator.

    Uses canonical Phase 3 execution_status values:
      NOT_EXECUTED     — policy said BLOCK; tool never invoked.
      PENDING_APPROVAL — policy said REQUIRE_HITL; waiting for human.
      EXECUTED         — tool ran (LOG_AND_ALLOW, or post-approval).
      REJECTED         — HITL was rejected; tool never invoked.
      FAILED           — tool raised an unexpected exception.

    approval_id links back to pending_approvals when the outcome is
    REQUIRE_HITL; it is None for BLOCK and LOG_AND_ALLOW.
    """

    __tablename__ = "agent_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    tool: Mapped[str] = mapped_column(String(255), nullable=False)
    parameters: Mapped[str] = mapped_column(Text, nullable=False)       # JSON
    decision: Mapped[str] = mapped_column(String(50), nullable=False)   # raw outcome
    execution_status: Mapped[str] = mapped_column(String(50), nullable=False)
    matched_rule: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_result: Mapped[str | None] = mapped_column(Text, nullable=True) # JSON
    approval_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # ── Phase 5 LLM trace columns (nullable for backward-compat) ───────────
    # user_message     — original natural language request from the user
    # proposed_action  — JSON of the LLM’s {tool, parameters} proposal
    # model_name       — LLM mode / model that generated the proposal
    user_message:    Mapped[str | None] = mapped_column(Text, nullable=True)
    proposed_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_name:      Mapped[str | None] = mapped_column(String(100), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id":       self.id,
            "timestamp":       self.timestamp.isoformat() if self.timestamp else None,
            "agent_id":        self.agent_id,
            "tool":            self.tool,
            "parameters":      json.loads(self.parameters) if self.parameters else {},
            "decision":        self.decision,
            "execution_status": self.execution_status,
            "matched_rule":    self.matched_rule,
            "reason":          self.reason,
            "tool_result":     json.loads(self.tool_result) if self.tool_result else None,
            "approval_id":     self.approval_id,
            # Phase 5 LLM trace (None when not routed through /chat)
            "user_message":    self.user_message,
            "proposed_action": json.loads(self.proposed_action) if self.proposed_action else None,
            "model_name":      self.model_name,
        }

    def __repr__(self) -> str:
        return (
            f"<AgentAction id={self.id} tool={self.tool!r} "
            f"decision={self.decision!r} status={self.execution_status!r}>"
        )
