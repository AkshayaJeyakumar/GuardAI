"""
GuardAI — Audit Persistence Layer

Thin functions that write to / read from the audit_logs table.
All business logic lives in guardrail.py; this module handles only DB I/O.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from models import AuditLog


def create_audit_log(
    db: Session,
    *,
    agent_id: str,
    tool: str,
    parameters: dict,
    decision: str,
    reason: Optional[str] = None,
    matched_rule: Optional[str] = None,
    execution_status: Optional[str] = None,
    tool_result: Optional[dict] = None,   # Phase 3: captures executed tool output
) -> AuditLog:
    """
    Insert a new audit record and return the persisted instance.

    Parameters
    ----------
    db : Session
        Active SQLAlchemy session (injected via FastAPI dependency).
    agent_id : str
        Identifier of the AI agent that requested the action.
    tool : str
        Name of the tool/action that was evaluated.
    parameters : dict
        Raw parameters dict passed to the policy engine.
    decision : str
        Policy outcome: 'BLOCK', 'REQUIRE_HITL', or 'LOG_AND_ALLOW'.
    reason : str, optional
        Human-readable explanation from the matching policy rule.
    matched_rule : str, optional
        ID of the policy rule that fired (None when the default fallback fires).
    execution_status : str, optional
        Lifecycle status: 'BLOCKED', 'PENDING', 'EXECUTED',
        'EXECUTED_AFTER_APPROVAL', or 'REJECTED'.
    """
    log = AuditLog(
        timestamp=datetime.now(timezone.utc),
        agent_id=agent_id,
        tool=tool,
        parameters=json.dumps(parameters),
        decision=decision,
        reason=reason,
        matched_rule=matched_rule,
        execution_status=execution_status,
        tool_result=json.dumps(tool_result) if tool_result is not None else None,
    )
    db.add(log)
    db.commit()
    db.refresh(log)
    return log


def get_recent_logs(db: Session, limit: int = 50) -> list[AuditLog]:
    """
    Return the *limit* most recent audit records, newest first.

    Parameters
    ----------
    db : Session
        Active SQLAlchemy session.
    limit : int
        Maximum number of rows to return (default 50, enforced by caller).
    """
    return (
        db.query(AuditLog)
        .order_by(AuditLog.timestamp.desc())
        .limit(limit)
        .all()
    )
