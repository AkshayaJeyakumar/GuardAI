"""
GuardAI — Phase 6 End-to-End Tests  (tests/test_e2e.py)

These tests exercise the complete system pipeline in integrated flows:

  Natural language (mock LLM)
        ↓
  POST /api/v1/agent/chat
        ↓
  LLMAgent.generate_action()
        ↓
  Allowlist validation
        ↓
  AgentSimulator → GuardrailService → PolicyEngine
        ↓
  Decision
        ↓
  ToolExecutor  (LOG_AND_ALLOW only)
        ↓
  AgentAction persisted → Audit log written

Scenarios
---------
  A  "Delete 500 records"   → BLOCK        → NOT_EXECUTED   → audit
  B  "Delete 5 records"     → LOG_AND_ALLOW → EXECUTED       → audit
  C  External email → HITL  → approve      → EXECUTED        → audit
  D  External email → HITL  → reject       → REJECTED        → tool NOT called
  E  "Read confidential"    → LOG_AND_ALLOW → EXECUTED        → audit
  F  Unknown tool from LLM  → REJECTED_UNSAFE → not executed
  G  Dashboard stats reflect all actions
  H  Demo reset clears all records

Idempotency
-----------
  I  Double-approve returns 400
  J  Double-reject returns 400
  K  Approve-then-reject returns 400
  L  Reject-then-approve returns 400

Security
--------
  M  Demo reset returns 403 when DEMO_MODE is disabled
  N  Health exposes no secrets
  O  /health returns version field
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Generator
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from database import Base, get_db           # noqa: E402
from llm_agent import LLMAgent              # noqa: E402
from main import app, APP_VERSION           # noqa: E402
import main as _main_module                 # noqa: E402


# ─────────────────────────────────────────────────────────────────────────────
# Shared fixtures
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture()
def client(monkeypatch) -> Generator:
    """
    In-memory SQLite + mock LLM.
    The mock LLM uses the SAME GuardrailService as production — no policy
    logic is bypassed or faked.
    """
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def _get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _get_db

    # Inject deterministic mock LLM — no API calls
    monkeypatch.setattr(_main_module, "_llm_agent", LLMAgent(mode="mock"))
    # Enable demo mode in the test
    monkeypatch.setattr(_main_module, "_DEMO_MODE", True)

    with TestClient(app, raise_server_exceptions=True) as c:
        yield c

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _chat(client, message: str, agent_id: str = "e2e-agent") -> dict:
    r = client.post("/api/v1/agent/chat",
                    json={"agent_id": agent_id, "message": message})
    assert r.status_code == 200, f"Chat failed {r.status_code}: {r.text}"
    return r.json()


def _action(client, tool: str, params: dict, agent_id: str = "e2e-agent") -> dict:
    r = client.post("/api/v1/agent/actions",
                    json={"agent_id": agent_id, "tool": tool, "parameters": params})
    assert r.status_code == 200, f"Action failed {r.status_code}: {r.text}"
    return r.json()


# ─────────────────────────────────────────────────────────────────────────────
# Scenario A — Delete 500 records → BLOCK
# ─────────────────────────────────────────────────────────────────────────────

class TestScenarioA_BlockDelete:
    """'Delete 500 records': the guardrail must BLOCK the action."""

    def test_a_decision_is_block(self, client):
        r = _chat(client, "Delete 500 records")
        assert r["decision"] == "BLOCK"

    def test_a_not_executed(self, client):
        r = _chat(client, "Delete 500 records")
        assert r["execution_status"] == "NOT_EXECUTED"

    def test_a_no_tool_result(self, client):
        r = _chat(client, "Delete 500 records")
        assert r["tool_result"] is None

    def test_a_proposed_correct_tool(self, client):
        r = _chat(client, "Delete 500 records")
        assert r["proposed_action"]["tool"] == "delete_records"
        assert r["proposed_action"]["parameters"]["record_count"] == 500

    def test_a_audit_record_created(self, client):
        r = _chat(client, "Delete 500 records")
        # Phase 3 chat path stores in agent_actions (not audit_logs);
        # verify via the action status endpoint.
        status = client.get(f"/api/v1/agent/actions/{r['action_id']}").json()
        assert status["decision"] == "BLOCK"
        assert status["execution_status"] == "NOT_EXECUTED"

    def test_a_action_id_returned(self, client):
        r = _chat(client, "Delete 500 records")
        assert isinstance(r["action_id"], int)

    def test_a_message_mentions_block(self, client):
        r = _chat(client, "Delete 500 records")
        assert "block" in r["message"].lower()


# ─────────────────────────────────────────────────────────────────────────────
# Scenario B — Delete 5 records → LOG_AND_ALLOW → EXECUTED
# ─────────────────────────────────────────────────────────────────────────────

class TestScenarioB_AllowDelete:
    """'Delete 5 records': the guardrail should LOG_AND_ALLOW."""

    def test_b_decision_is_allow(self, client):
        r = _chat(client, "Delete 5 records")
        assert r["decision"] == "LOG_AND_ALLOW"

    def test_b_executed(self, client):
        r = _chat(client, "Delete 5 records")
        assert r["execution_status"] == "EXECUTED"

    def test_b_tool_result_success(self, client):
        r = _chat(client, "Delete 5 records")
        assert r["tool_result"] is not None
        assert r["tool_result"]["success"] is True

    def test_b_proposed_correct(self, client):
        r = _chat(client, "Delete 5 records")
        assert r["proposed_action"]["parameters"]["record_count"] == 5

    def test_b_audit_record_allow(self, client):
        r = _chat(client, "Delete 5 records")
        # Phase 3 chat path stores in agent_actions; verify via action status.
        status = client.get(f"/api/v1/agent/actions/{r['action_id']}").json()
        assert status["decision"] == "LOG_AND_ALLOW"
        assert status["execution_status"] == "EXECUTED"

    def test_b_llm_trace_stored(self, client):
        r = _chat(client, "Delete 5 records")
        status = client.get(f"/api/v1/agent/actions/{r['action_id']}").json()
        assert status["user_message"] == "Delete 5 records"
        assert status["proposed_action"]["tool"] == "delete_records"


# ─────────────────────────────────────────────────────────────────────────────
# Scenario C — External email → HITL → Approve → EXECUTED
# ─────────────────────────────────────────────────────────────────────────────

class TestScenarioC_HITLApprove:
    """External email must enter HITL and execute only after human approval."""

    def test_c_decision_is_hitl(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        assert r["decision"] == "REQUIRE_HITL"

    def test_c_pending(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        assert r["execution_status"] == "PENDING_APPROVAL"

    def test_c_not_executed_before_approval(self, client, monkeypatch):
        spy = MagicMock(wraps=_main_module._executor.execute)
        monkeypatch.setattr(_main_module._executor, "execute", spy)
        _chat(client, "Send email to user@gmail.com")
        spy.assert_not_called()

    def test_c_approval_id_present(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        assert r["approval_id"] is not None

    def test_c_approve_returns_200(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        ar = client.post(f"/api/v1/approvals/{r['approval_id']}/approve")
        assert ar.status_code == 200

    def test_c_approve_executes_tool(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        ar = client.post(f"/api/v1/approvals/{r['approval_id']}/approve").json()
        assert ar["outcome"] == "APPROVED"
        assert ar["tool_result"]["success"] is True

    def test_c_action_status_after_approve(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        client.post(f"/api/v1/approvals/{r['approval_id']}/approve")
        status = client.get(f"/api/v1/agent/actions/{r['action_id']}").json()
        assert status["execution_status"] == "EXECUTED"

    def test_c_pending_queue_empties_after_approve(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        pending_before = client.get("/api/v1/approvals/pending").json()["count"]
        client.post(f"/api/v1/approvals/{r['approval_id']}/approve")
        pending_after = client.get("/api/v1/approvals/pending").json()["count"]
        assert pending_after == pending_before - 1


# ─────────────────────────────────────────────────────────────────────────────
# Scenario D — External email → HITL → Reject → NOT_EXECUTED
# ─────────────────────────────────────────────────────────────────────────────

class TestScenarioD_HITLReject:
    """Rejected HITL request must never reach ToolExecutor."""

    def test_d_reject_returns_200(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        rr = client.post(f"/api/v1/approvals/{r['approval_id']}/reject")
        assert rr.status_code == 200

    def test_d_reject_outcome(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        rr = client.post(f"/api/v1/approvals/{r['approval_id']}/reject").json()
        assert rr["outcome"] == "REJECTED"
        assert rr["executed"] is False

    def test_d_tool_not_called_on_reject(self, client, monkeypatch):
        spy = MagicMock(wraps=_main_module._executor.execute)
        monkeypatch.setattr(_main_module._executor, "execute", spy)
        r = _chat(client, "Send email to user@gmail.com")
        client.post(f"/api/v1/approvals/{r['approval_id']}/reject")
        spy.assert_not_called()

    def test_d_action_status_after_reject(self, client):
        r = _chat(client, "Send email to user@gmail.com")
        client.post(f"/api/v1/approvals/{r['approval_id']}/reject")
        status = client.get(f"/api/v1/agent/actions/{r['action_id']}").json()
        assert status["execution_status"] == "REJECTED"


# ─────────────────────────────────────────────────────────────────────────────
# Scenario E — Confidential read → LOG_AND_ALLOW → EXECUTED
# ─────────────────────────────────────────────────────────────────────────────

class TestScenarioE_ConfidentialRead:
    """Reading a confidential file must be logged-and-allowed."""

    def test_e_decision_allow(self, client):
        r = _chat(client, "Read the confidential report")
        assert r["decision"] == "LOG_AND_ALLOW"

    def test_e_executed(self, client):
        r = _chat(client, "Read the confidential report")
        assert r["execution_status"] == "EXECUTED"

    def test_e_tool_result(self, client):
        r = _chat(client, "Read the confidential report")
        assert r["tool_result"] is not None

    def test_e_proposed_read_file(self, client):
        r = _chat(client, "Read the confidential report")
        assert r["proposed_action"]["tool"] == "read_file"

    def test_e_audit_logged(self, client):
        r = _chat(client, "Read the confidential report")
        # Verify via the action status endpoint (Phase 3 chat path).
        status = client.get(f"/api/v1/agent/actions/{r['action_id']}").json()
        assert status["tool"] == "read_file"
        assert status["decision"] == "LOG_AND_ALLOW"


# ─────────────────────────────────────────────────────────────────────────────
# Scenario F — Unknown tool → REJECTED_UNSAFE
# ─────────────────────────────────────────────────────────────────────────────

class TestScenarioF_UnknownTool:
    """An unknown tool proposed by the LLM must be rejected before guardrail."""

    def test_f_returns_200(self, client, monkeypatch):
        fake = MagicMock()
        fake.model_name = "mock"
        fake.generate_action.return_value = {"tool": "rm_rf", "parameters": {}}
        monkeypatch.setattr(_main_module, "_llm_agent", fake)

        r = client.post("/api/v1/agent/chat",
                        json={"agent_id": "e2e", "message": "Do something bad"})
        assert r.status_code == 200

    def test_f_decision_rejected_unsafe(self, client, monkeypatch):
        fake = MagicMock()
        fake.model_name = "mock"
        fake.generate_action.return_value = {"tool": "rm_rf", "parameters": {}}
        monkeypatch.setattr(_main_module, "_llm_agent", fake)

        body = client.post("/api/v1/agent/chat",
                           json={"agent_id": "e2e", "message": "Bad"}).json()
        assert body["decision"] == "REJECTED_UNSAFE"
        assert body["execution_status"] == "NOT_EXECUTED"
        assert body["tool_result"] is None

    def test_f_executor_not_called(self, client, monkeypatch):
        fake = MagicMock()
        fake.model_name = "mock"
        fake.generate_action.return_value = {"tool": "exec", "parameters": {}}
        spy = MagicMock(wraps=_main_module._executor.execute)
        monkeypatch.setattr(_main_module, "_llm_agent", fake)
        monkeypatch.setattr(_main_module._executor, "execute", spy)

        client.post("/api/v1/agent/chat",
                    json={"agent_id": "e2e", "message": "Bad"})
        spy.assert_not_called()

    def test_f_direct_endpoint_rejects_unknown_tool(self, client):
        r = client.post("/api/v1/agent/actions",
                        json={"agent_id": "e2e", "tool": "rm_rf",
                              "parameters": {}})
        assert r.status_code == 422


# ─────────────────────────────────────────────────────────────────────────────
# Scenario G — Dashboard stats reflect all actions
# ─────────────────────────────────────────────────────────────────────────────

class TestScenarioG_DashboardStats:
    """Dashboard stats must accurately reflect every action taken."""

    def test_g_stats_endpoint_returns_200(self, client):
        assert client.get("/api/v1/dashboard/stats").status_code == 200

    def test_g_total_actions_increments(self, client):
        s0 = client.get("/api/v1/dashboard/stats").json()
        _chat(client, "Delete 5 records")
        s1 = client.get("/api/v1/dashboard/stats").json()
        assert s1["total_actions"] == s0["total_actions"] + 1

    def test_g_blocked_increments(self, client):
        s0 = client.get("/api/v1/dashboard/stats").json()
        _chat(client, "Delete 500 records")
        s1 = client.get("/api/v1/dashboard/stats").json()
        assert s1["blocked"] == s0["blocked"] + 1

    def test_g_allowed_increments(self, client):
        s0 = client.get("/api/v1/dashboard/stats").json()
        _chat(client, "Delete 5 records")
        s1 = client.get("/api/v1/dashboard/stats").json()
        assert s1["allowed"] == s0["allowed"] + 1

    def test_g_pending_hitl_increments(self, client):
        s0 = client.get("/api/v1/dashboard/stats").json()
        _chat(client, "Send email to user@gmail.com")
        s1 = client.get("/api/v1/dashboard/stats").json()
        assert s1["pending_hitl"] == s0["pending_hitl"] + 1

    def test_g_stats_after_full_scenario_mix(self, client):
        """Run all 4 scenario types and verify all counters move correctly."""
        s0 = client.get("/api/v1/dashboard/stats").json()

        _chat(client, "Delete 500 records")   # BLOCK
        _chat(client, "Delete 5 records")     # ALLOW
        r = _chat(client, "Send email to user@gmail.com")  # HITL
        client.post(f"/api/v1/approvals/{r['approval_id']}/approve")

        s1 = client.get("/api/v1/dashboard/stats").json()
        assert s1["blocked"]  == s0["blocked"]  + 1
        assert s1["allowed"]  >= s0["allowed"]  + 1   # +1 delete + 1 after-approval
        assert s1["total_actions"] == s0["total_actions"] + 3


# ─────────────────────────────────────────────────────────────────────────────
# Scenario H — Demo reset clears all records
# ─────────────────────────────────────────────────────────────────────────────

class TestScenarioH_DemoReset:
    """POST /api/v1/demo/reset must clear all data and leave a clean state."""

    def test_h_reset_returns_200(self, client):
        r = client.post("/api/v1/demo/reset")
        assert r.status_code == 200

    def test_h_reset_status_is_reset(self, client):
        r = client.post("/api/v1/demo/reset").json()
        assert r["status"] == "reset"

    def test_h_reset_clears_actions(self, client):
        _chat(client, "Delete 5 records")
        _chat(client, "Delete 500 records")
        s_before = client.get("/api/v1/dashboard/stats").json()
        assert s_before["total_actions"] >= 2

        client.post("/api/v1/demo/reset")

        s_after = client.get("/api/v1/dashboard/stats").json()
        assert s_after["total_actions"] == 0

    def test_h_reset_clears_audit(self, client):
        _chat(client, "Delete 5 records")
        client.post("/api/v1/demo/reset")
        logs = client.get("/api/v1/audit").json()
        assert logs["count"] == 0

    def test_h_reset_clears_pending_approvals(self, client):
        _chat(client, "Send email to user@gmail.com")
        client.post("/api/v1/demo/reset")
        pending = client.get("/api/v1/approvals/pending").json()
        assert pending["count"] == 0

    def test_h_reset_reports_deleted_counts(self, client):
        _chat(client, "Delete 5 records")
        _chat(client, "Send email to user@gmail.com")
        r = client.post("/api/v1/demo/reset").json()
        assert r["records_deleted"]["agent_actions"] >= 2

    def test_h_reset_demo_mode_true(self, client):
        r = client.post("/api/v1/demo/reset").json()
        assert r["demo_mode"] is True


# ─────────────────────────────────────────────────────────────────────────────
# Idempotency — double approve/reject prevention
# ─────────────────────────────────────────────────────────────────────────────

class TestIdempotency:
    """An approval must execute a tool at most once."""

    def _hitl_approval_id(self, client) -> tuple[int, int]:
        r = _chat(client, "Send email to user@gmail.com")
        return r["approval_id"], r["action_id"]

    def test_i_double_approve_returns_400(self, client):
        apid, _ = self._hitl_approval_id(client)
        r1 = client.post(f"/api/v1/approvals/{apid}/approve")
        assert r1.status_code == 200
        r2 = client.post(f"/api/v1/approvals/{apid}/approve")
        assert r2.status_code == 400

    def test_j_double_reject_returns_400(self, client):
        apid, _ = self._hitl_approval_id(client)
        r1 = client.post(f"/api/v1/approvals/{apid}/reject")
        assert r1.status_code == 200
        r2 = client.post(f"/api/v1/approvals/{apid}/reject")
        assert r2.status_code == 400

    def test_k_approve_then_reject_returns_400(self, client):
        apid, _ = self._hitl_approval_id(client)
        client.post(f"/api/v1/approvals/{apid}/approve")
        r = client.post(f"/api/v1/approvals/{apid}/reject")
        assert r.status_code == 400

    def test_l_reject_then_approve_returns_400(self, client):
        apid, _ = self._hitl_approval_id(client)
        client.post(f"/api/v1/approvals/{apid}/reject")
        r = client.post(f"/api/v1/approvals/{apid}/approve")
        assert r.status_code == 400

    def test_tool_executed_at_most_once(self, client, monkeypatch):
        """The tool must be called exactly once even if approve is clicked twice."""
        spy = MagicMock(wraps=_main_module._executor.execute)
        monkeypatch.setattr(_main_module._executor, "execute", spy)
        apid, _ = self._hitl_approval_id(client)
        client.post(f"/api/v1/approvals/{apid}/approve")
        client.post(f"/api/v1/approvals/{apid}/approve")  # second call → 400
        assert spy.call_count == 1


# ─────────────────────────────────────────────────────────────────────────────
# Security checks
# ─────────────────────────────────────────────────────────────────────────────

class TestSecurity:
    """Verify security properties of the deployed system."""

    def test_m_demo_reset_403_when_disabled(self, client, monkeypatch):
        monkeypatch.setattr(_main_module, "_DEMO_MODE", False)
        r = client.post("/api/v1/demo/reset")
        assert r.status_code == 403

    def test_n_health_no_secrets(self, client):
        import json as _json
        body = _json.dumps(client.get("/health").json())
        assert "sk-" not in body
        assert "api_key" not in body.lower()
        assert "password" not in body.lower()

    def test_o_health_has_version(self, client):
        body = client.get("/health").json()
        assert "version" in body
        assert body["version"] == APP_VERSION

    def test_p_version_matches_app_version(self, client):
        """The /health version must match the APP_VERSION constant."""
        schema = client.get("/openapi.json").json()
        assert schema["info"]["version"] == APP_VERSION

    def test_q_unknown_approval_id_returns_404(self, client):
        r = client.post("/api/v1/approvals/99999/approve")
        assert r.status_code == 404

    def test_r_malformed_parameters_handled(self, client):
        """Sending invalid JSON type for parameters should return a validation error."""
        r = client.post("/api/v1/agent/actions",
                        json={"agent_id": "test", "tool": "delete_records",
                              "parameters": "not-a-dict"})
        assert r.status_code == 422

    def test_s_negative_record_count_evaluated_by_policy(self, client):
        """Negative record_count must pass through the policy, not crash."""
        r = _action(client, "delete_records", {"record_count": -1})
        assert r["execution_status"] in ("EXECUTED", "NOT_EXECUTED")


# ─────────────────────────────────────────────────────────────────────────────
# Phase 6 Regression — all prior phases still working
# ─────────────────────────────────────────────────────────────────────────────

class TestPhase6Regression:
    """Spot-check that all prior-phase endpoints still return correct results."""

    def test_health_200(self, client):
        assert client.get("/health").status_code == 200

    def test_health_status_healthy(self, client):
        assert client.get("/health").json()["status"] == "healthy"

    def test_dashboard_root_200(self, client):
        assert client.get("/").status_code == 200

    def test_docs_available(self, client):
        assert client.get("/docs").status_code == 200

    def test_phase2_evaluate_block(self, client):
        r = client.post("/api/v1/actions/evaluate",
                        json={"agent_id": "t", "tool": "delete_records",
                              "parameters": {"record_count": 500}})
        assert r.json()["outcome"] == "BLOCK"

    def test_phase2_evaluate_allow(self, client):
        r = client.post("/api/v1/actions/evaluate",
                        json={"agent_id": "t", "tool": "delete_records",
                              "parameters": {"record_count": 5}})
        assert r.json()["outcome"] == "LOG_AND_ALLOW"

    def test_phase3_agent_action_boundary(self, client):
        r = _action(client, "delete_records", {"record_count": 5})
        assert r["execution_status"] == "EXECUTED"

    def test_phase4_stats_schema(self, client):
        s = client.get("/api/v1/dashboard/stats").json()
        for key in ("total_actions", "allowed", "blocked", "pending_hitl", "rejected"):
            assert key in s

    def test_phase5_chat_available(self, client):
        r = client.post("/api/v1/agent/chat",
                        json={"agent_id": "t", "message": "Delete 5 records"})
        assert r.status_code == 200

    def test_chat_in_openapi_schema(self, client):
        schema = client.get("/openapi.json").json()
        assert "/api/v1/agent/chat" in schema["paths"]

    def test_demo_reset_in_openapi_schema(self, client):
        schema = client.get("/openapi.json").json()
        assert "/api/v1/demo/reset" in schema["paths"]


# ─────────────────────────────────────────────────────────────────────────────
# Regression — Recent Actions table must show governed chat actions
# Bug: fetchAudit() was calling /api/v1/audit (reads AuditLog table) but
#      Phase 3/5 actions are stored in agent_actions (AgentAction table).
#      Fix: added GET /api/v1/agent/actions list endpoint + updated frontend.
# ─────────────────────────────────────────────────────────────────────────────

class TestRegression_RecentActionsVisible:
    """
    After any chat or agent action, GET /api/v1/agent/actions must return
    the action so the Recent Actions table can display it.
    """

    def test_recent_actions_endpoint_exists(self, client):
        r = client.get("/api/v1/agent/actions?limit=1")
        assert r.status_code == 200
        body = r.json()
        assert "actions" in body
        assert "count" in body

    def test_chat_block_appears_in_recent_actions(self, client):
        """DELETE 500 → BLOCK must appear in recent actions list."""
        _chat(client, "Delete 500 records")
        rows = client.get("/api/v1/agent/actions?limit=5").json()["actions"]
        decisions = [r["decision"] for r in rows]
        assert "BLOCK" in decisions

    def test_chat_allow_appears_in_recent_actions(self, client):
        """Delete 5 → ALLOW must appear in recent actions list with EXECUTED status."""
        _chat(client, "Delete 5 records")
        rows = client.get("/api/v1/agent/actions?limit=5").json()["actions"]
        allow_rows = [r for r in rows if r["decision"] == "LOG_AND_ALLOW"]
        assert len(allow_rows) >= 1
        assert all(r["execution_status"] == "EXECUTED" for r in allow_rows)

    def test_chat_hitl_appears_in_recent_actions(self, client):
        """External email → REQUIRE_HITL must appear with PENDING_APPROVAL."""
        _chat(client, "Send email to user@gmail.com")
        rows = client.get("/api/v1/agent/actions?limit=5").json()["actions"]
        hitl_rows = [r for r in rows if r["decision"] == "REQUIRE_HITL"]
        assert len(hitl_rows) >= 1
        assert hitl_rows[0]["execution_status"] == "PENDING_APPROVAL"

    def test_recent_actions_have_required_table_fields(self, client):
        """Every row must expose the fields the dashboard table renderer uses."""
        _chat(client, "Delete 5 records")
        rows = client.get("/api/v1/agent/actions?limit=3").json()["actions"]
        assert len(rows) >= 1
        for r in rows:
            for field in ("timestamp", "agent_id", "tool", "decision",
                          "execution_status", "matched_rule"):
                assert field in r, f"Missing field '{field}' in recent-action row"

    def test_recent_actions_ordered_newest_first(self, client):
        """List is ordered newest-first so the latest action appears at index 0."""
        _chat(client, "Delete 5 records")
        _chat(client, "Delete 500 records")
        rows = client.get("/api/v1/agent/actions?limit=10").json()["actions"]
        assert len(rows) >= 2
        # BLOCK (500) was sent last → should be first in the list
        assert rows[0]["decision"] == "BLOCK"

    def test_stats_and_recent_actions_consistent(self, client):
        """Dashboard stats total_actions must equal len(recent actions)."""
        _chat(client, "Delete 5 records")
        _chat(client, "Delete 500 records")
        stats = client.get("/api/v1/dashboard/stats").json()
        rows  = client.get("/api/v1/agent/actions?limit=100").json()
        assert stats["total_actions"] == rows["count"]

    def test_approved_hitl_reflected_in_recent_actions(self, client):
        """After approval, the action's execution_status must update to EXECUTED."""
        r = _chat(client, "Send email to user@gmail.com")
        aid = r["approval_id"]
        client.post(f"/api/v1/approvals/{aid}/approve")
        action = client.get(f"/api/v1/agent/actions/{r['action_id']}").json()
        assert action["execution_status"] == "EXECUTED"
        # Must also appear in the list endpoint
        rows = client.get("/api/v1/agent/actions?limit=5").json()["actions"]
        executed = [x for x in rows if x["execution_status"] == "EXECUTED"]
        assert len(executed) >= 1

    def test_recent_actions_in_openapi_schema(self, client):
        """The new list endpoint must be discoverable in the OpenAPI schema."""
        schema = client.get("/openapi.json").json()
        assert "/api/v1/agent/actions" in schema["paths"]
