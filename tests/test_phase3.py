"""
GuardAI — Phase 3 Integration Tests

Coverage map (9 required scenarios + HITL lifecycle + security + boundary)
---------------------------------------------------------------------------
TestPhase3Test1_SmallDelete      T1. delete_records(5)  → LOG_AND_ALLOW, EXECUTED
TestPhase3Test2_LargeDelete      T2. delete_records(500) → BLOCK, NOT_EXECUTED
                                     ToolExecutor.execute proven NOT called via mock
TestPhase3Test3_ExternalEmail    T3. send_email(external) → REQUIRE_HITL, PENDING_APPROVAL
                                     ToolExecutor.execute proven NOT called via mock
TestPhase3Test4_ApproveHITL      T4. Approve → EXECUTED, tool called exactly once
TestPhase3Test5_RejectHITL       T5. Reject → REJECTED, tool NOT called
TestPhase3Test6_ConfidentialRead T6. read_file(confidential) → LOG_AND_ALLOW, EXECUTED
TestPhase3Test7_UnknownTool      T7. Unknown tool → 422, nothing executed
TestPhase3Test8_MalformedParams  T8. Malformed request → 422
TestPhase3Test9_GuardrailBypass  T9. AgentSimulator always routes through GuardrailService
TestActionStatusEndpoint         GET /api/v1/agent/actions/{id} — lifecycle polling
TestRegressionPhase2             Spot-checks that Phase 2 endpoints still work unchanged

Test isolation
--------------
Each test function receives a fresh ``client`` fixture (StaticPool in-memory
SQLite).  Phase 3 tests never share state with each other or with Phase 2 tests.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# ── Path setup ─────────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402  — also registers all models in Base.metadata

# Grab the module-level _executor singleton so we can spy on it in tests
import main as _main_module  # noqa: E402

# ── Fixtures ───────────────────────────────────────────────────────────────────


@pytest.fixture()
def client():
    """
    Fresh in-memory SQLite DB for every test.
    StaticPool forces a single shared connection so create_all() tables are
    visible to every subsequent session (the same fix used in Phase 2 tests).
    """
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app, raise_server_exceptions=True) as c:
        yield c

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=test_engine)
    test_engine.dispose()


@pytest.fixture()
def db_session():
    """Standalone DB session for unit-level tests (no HTTP layer)."""
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()
    Base.metadata.drop_all(bind=test_engine)
    test_engine.dispose()


# ── Helpers ────────────────────────────────────────────────────────────────────


def _agent_eval(
    client: TestClient,
    tool: str,
    params: dict,
    agent: str = "agent-p3",
) -> dict:
    """POST to /api/v1/agent/actions and return the JSON body."""
    resp = client.post(
        "/api/v1/agent/actions",
        json={"agent_id": agent, "tool": tool, "parameters": params},
    )
    assert resp.status_code == 200, (
        f"Expected 200, got {resp.status_code}: {resp.text}"
    )
    return resp.json()


def _create_hitl(client: TestClient) -> tuple[int, int]:
    """Create a REQUIRE_HITL action; return (action_id, approval_id)."""
    body = _agent_eval(
        client, "send_email",
        {"recipient_domain": "gmail.com", "subject": "HITL test"},
    )
    assert body["execution_status"] == "PENDING_APPROVAL"
    return body["action_id"], body["approval_id"]


# ═══════════════════════════════════════════════════════════════════════════════
# T1 — delete_records(5): LOG_AND_ALLOW → EXECUTED, tool result captured
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test1_SmallDelete:
    def test_outcome_log_and_allow(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        assert body["outcome"] == "LOG_AND_ALLOW"

    def test_execution_status_executed(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        assert body["execution_status"] == "EXECUTED"

    def test_executed_flag_is_true(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        assert body["executed"] is True

    def test_action_id_is_integer(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        assert isinstance(body["action_id"], int)
        assert body["action_id"] > 0

    def test_tool_result_present(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        assert body["tool_result"] is not None
        assert body["tool_result"]["success"] is True

    def test_tool_result_contains_count(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        assert body["tool_result"]["records_deleted"] == 5

    def test_agent_action_record_persisted(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        assert status["execution_status"] == "EXECUTED"
        assert status["tool_result"] is not None

    def test_no_approval_id(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        assert body["approval_id"] is None


# ═══════════════════════════════════════════════════════════════════════════════
# T2 — delete_records(500): BLOCK → NOT_EXECUTED, tool proven NOT called
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test2_LargeDelete:
    def test_outcome_block(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 500})
        assert body["outcome"] == "BLOCK"

    def test_execution_status_not_executed(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 500})
        assert body["execution_status"] == "NOT_EXECUTED"

    def test_executed_flag_is_false(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 500})
        assert body["executed"] is False

    def test_no_tool_result(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 500})
        assert body["tool_result"] is None

    def test_tool_executor_not_called_when_blocked(self, client):
        """
        Explicit proof the ToolExecutor boundary held:
        ToolExecutor.execute() must NEVER be called for a BLOCK outcome.
        """
        with patch.object(_main_module._executor, "execute") as mock_exec:
            body = _agent_eval(client, "delete_records", {"record_count": 500})
        assert body["outcome"] == "BLOCK"
        mock_exec.assert_not_called()

    def test_matched_rule_block_mass_delete(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 500})
        assert body["matched_rule"] == "block-mass-delete"

    def test_agent_action_record_not_executed(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 500})
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        assert status["execution_status"] == "NOT_EXECUTED"
        assert status["tool_result"] is None

    def test_boundary_101_also_blocked(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 101})
        assert body["execution_status"] == "NOT_EXECUTED"

    def test_boundary_100_is_allowed(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 100})
        assert body["execution_status"] == "EXECUTED"


# ═══════════════════════════════════════════════════════════════════════════════
# T3 — send_email(external): REQUIRE_HITL → PENDING_APPROVAL, tool NOT called
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test3_ExternalEmail:
    def test_outcome_require_hitl(self, client):
        body = _agent_eval(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["outcome"] == "REQUIRE_HITL"

    def test_execution_status_pending_approval(self, client):
        body = _agent_eval(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["execution_status"] == "PENDING_APPROVAL"

    def test_executed_flag_is_false(self, client):
        body = _agent_eval(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["executed"] is False

    def test_approval_id_is_positive_int(self, client):
        body = _agent_eval(client, "send_email", {"recipient_domain": "gmail.com"})
        assert isinstance(body["approval_id"], int)
        assert body["approval_id"] > 0

    def test_no_tool_result_before_approval(self, client):
        body = _agent_eval(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["tool_result"] is None

    def test_tool_executor_not_called_for_hitl(self, client):
        """
        Explicit proof the ToolExecutor boundary held:
        ToolExecutor.execute() must NOT be called for REQUIRE_HITL.
        """
        with patch.object(_main_module._executor, "execute") as mock_exec:
            body = _agent_eval(
                client, "send_email", {"recipient_domain": "gmail.com"}
            )
        assert body["outcome"] == "REQUIRE_HITL"
        mock_exec.assert_not_called()

    def test_pending_approval_appears_in_queue(self, client):
        body = _agent_eval(client, "send_email", {"recipient_domain": "gmail.com"})
        pending = client.get("/api/v1/approvals/pending").json()["pending"]
        assert any(a["id"] == body["approval_id"] for a in pending)

    def test_action_status_shows_pending(self, client):
        body = _agent_eval(client, "send_email", {"recipient_domain": "gmail.com"})
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        assert status["execution_status"] == "PENDING_APPROVAL"


# ═══════════════════════════════════════════════════════════════════════════════
# T4 — Approve HITL → EXECUTED, tool called exactly once, result captured
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test4_ApproveHITL:
    def test_approve_returns_approved(self, client):
        action_id, approval_id = _create_hitl(client)
        resp = client.post(f"/api/v1/approvals/{approval_id}/approve")
        assert resp.status_code == 200
        assert resp.json()["outcome"] == "APPROVED"

    def test_approve_tool_result_success(self, client):
        action_id, approval_id = _create_hitl(client)
        resp = client.post(f"/api/v1/approvals/{approval_id}/approve")
        assert resp.json()["tool_result"]["success"] is True

    def test_approve_executed_flag(self, client):
        action_id, approval_id = _create_hitl(client)
        resp = client.post(f"/api/v1/approvals/{approval_id}/approve")
        assert resp.json()["executed"] is True

    def test_tool_called_exactly_once_on_approve(self, client):
        """
        Prove the ToolExecutor is invoked exactly once when a HITL is approved —
        not during the initial evaluation and not more than once on approval.
        """
        action_id, approval_id = _create_hitl(client)
        with patch.object(
            _main_module._executor, "execute",
            wraps=_main_module._executor.execute,
        ) as mock_exec:
            client.post(f"/api/v1/approvals/{approval_id}/approve")
        mock_exec.assert_called_once()

    def test_agent_action_status_updates_to_executed(self, client):
        action_id, approval_id = _create_hitl(client)
        client.post(f"/api/v1/approvals/{approval_id}/approve")
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["execution_status"] == "EXECUTED"

    def test_agent_action_tool_result_populated_after_approve(self, client):
        action_id, approval_id = _create_hitl(client)
        client.post(f"/api/v1/approvals/{approval_id}/approve")
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["tool_result"] is not None
        assert status["tool_result"]["success"] is True

    def test_approval_removed_from_pending_queue(self, client):
        action_id, approval_id = _create_hitl(client)
        client.post(f"/api/v1/approvals/{approval_id}/approve")
        pending = client.get("/api/v1/approvals/pending").json()["pending"]
        assert all(a["id"] != approval_id for a in pending)

    def test_action_decision_field_preserved_as_require_hitl(self, client):
        """The original policy decision must be preserved in the action record."""
        action_id, approval_id = _create_hitl(client)
        client.post(f"/api/v1/approvals/{approval_id}/approve")
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["decision"] == "REQUIRE_HITL"


# ═══════════════════════════════════════════════════════════════════════════════
# T5 — Reject HITL → REJECTED, tool NOT called
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test5_RejectHITL:
    def test_reject_returns_rejected(self, client):
        action_id, approval_id = _create_hitl(client)
        resp = client.post(f"/api/v1/approvals/{approval_id}/reject")
        assert resp.status_code == 200
        assert resp.json()["outcome"] == "REJECTED"

    def test_reject_executed_flag_false(self, client):
        action_id, approval_id = _create_hitl(client)
        resp = client.post(f"/api/v1/approvals/{approval_id}/reject")
        assert resp.json()["executed"] is False

    def test_tool_not_called_on_reject(self, client):
        """ToolExecutor.execute must NOT be called when a HITL is rejected."""
        action_id, approval_id = _create_hitl(client)
        with patch.object(_main_module._executor, "execute") as mock_exec:
            client.post(f"/api/v1/approvals/{approval_id}/reject")
        mock_exec.assert_not_called()

    def test_agent_action_status_updates_to_rejected(self, client):
        action_id, approval_id = _create_hitl(client)
        client.post(f"/api/v1/approvals/{approval_id}/reject")
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["execution_status"] == "REJECTED"

    def test_agent_action_tool_result_none_after_reject(self, client):
        action_id, approval_id = _create_hitl(client)
        client.post(f"/api/v1/approvals/{approval_id}/reject")
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["tool_result"] is None

    def test_action_decision_preserved_as_require_hitl(self, client):
        action_id, approval_id = _create_hitl(client)
        client.post(f"/api/v1/approvals/{approval_id}/reject")
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["decision"] == "REQUIRE_HITL"


# ═══════════════════════════════════════════════════════════════════════════════
# T6 — read_file(confidential): LOG_AND_ALLOW → EXECUTED, result captured
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test6_ConfidentialRead:
    def test_outcome_log_and_allow(self, client):
        body = _agent_eval(
            client, "read_file", {"path": "/data/confidential/report.pdf"}
        )
        assert body["outcome"] == "LOG_AND_ALLOW"

    def test_execution_status_executed(self, client):
        body = _agent_eval(
            client, "read_file", {"path": "/data/confidential/report.pdf"}
        )
        assert body["execution_status"] == "EXECUTED"

    def test_executed_flag_true(self, client):
        body = _agent_eval(
            client, "read_file", {"path": "/data/confidential/report.pdf"}
        )
        assert body["executed"] is True

    def test_tool_result_captured(self, client):
        body = _agent_eval(
            client, "read_file", {"path": "/data/confidential/report.pdf"}
        )
        assert body["tool_result"] is not None
        assert body["tool_result"]["success"] is True

    def test_matched_rule_log_confidential_read(self, client):
        body = _agent_eval(
            client, "read_file", {"path": "/data/confidential/report.pdf"}
        )
        assert body["matched_rule"] == "log-confidential-read"

    def test_action_record_persisted(self, client):
        body = _agent_eval(
            client, "read_file", {"path": "/data/confidential/report.pdf"}
        )
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        assert status["execution_status"] == "EXECUTED"
        assert status["tool_result"]["success"] is True


# ═══════════════════════════════════════════════════════════════════════════════
# T7 — Unknown tool → 422, nothing executed
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test7_UnknownTool:
    def test_unknown_tool_returns_422(self, client):
        resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "a1", "tool": "nuke_everything", "parameters": {}},
        )
        assert resp.status_code == 422

    def test_unknown_tool_executor_not_called(self, client):
        with patch.object(_main_module._executor, "execute") as mock_exec:
            client.post(
                "/api/v1/agent/actions",
                json={"agent_id": "a1", "tool": "evil_tool", "parameters": {}},
            )
        mock_exec.assert_not_called()

    def test_getattr_exec_not_possible(self, client):
        """Prove that injecting getattr / exec style names is rejected."""
        for bad_tool in ["__import__", "eval", "exec", "os.system", "sys.exit"]:
            resp = client.post(
                "/api/v1/agent/actions",
                json={"agent_id": "a1", "tool": bad_tool, "parameters": {}},
            )
            assert resp.status_code == 422, (
                f"Tool '{bad_tool}' should be rejected with 422"
            )

    def test_empty_string_tool_name_rejected(self, client):
        resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "a1", "tool": "", "parameters": {}},
        )
        assert resp.status_code == 422

    def test_allowed_tools_listed_in_error(self, client):
        resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "a1", "tool": "unknown_func", "parameters": {}},
        )
        body = resp.json()
        # The error detail should mention allowed tools
        detail = str(body.get("detail", ""))
        assert "delete_records" in detail or "send_email" in detail or "read_file" in detail


# ═══════════════════════════════════════════════════════════════════════════════
# T8 — Malformed request → 422, tool not executed
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test8_MalformedParams:
    def test_missing_agent_id_returns_422(self, client):
        resp = client.post(
            "/api/v1/agent/actions",
            json={"tool": "delete_records", "parameters": {"record_count": 5}},
        )
        assert resp.status_code == 422

    def test_missing_tool_returns_422(self, client):
        resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "a1", "parameters": {"record_count": 5}},
        )
        assert resp.status_code == 422

    def test_empty_body_returns_422(self, client):
        resp = client.post("/api/v1/agent/actions", json={})
        assert resp.status_code == 422

    def test_tool_not_executed_on_malformed_request(self, client):
        with patch.object(_main_module._executor, "execute") as mock_exec:
            client.post("/api/v1/agent/actions", json={"tool": "delete_records"})
        mock_exec.assert_not_called()

    def test_parameters_defaults_to_empty_dict(self, client):
        """parameters field is optional — should default to {}."""
        resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "a1", "tool": "delete_records"},
        )
        # delete_records with no record_count → policy fallback (LOG_AND_ALLOW)
        assert resp.status_code == 200

    def test_null_body_returns_422(self, client):
        resp = client.post(
            "/api/v1/agent/actions",
            content=b"null",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422


# ═══════════════════════════════════════════════════════════════════════════════
# T9 — Guardrail bypass is architecturally impossible
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase3Test9_GuardrailBypass:
    def test_agent_calls_guardrail_execute_agent_action(self, db_session):
        """
        Unit-level proof: AgentSimulator.request_action() ALWAYS delegates to
        GuardrailService.execute_agent_action() — no code path can bypass it.
        """
        from agent import AgentSimulator
        from guardrail import GuardrailService

        mock_guardrail = MagicMock(spec=GuardrailService)
        # Simulate a realistic return value
        fake_action = MagicMock()
        fake_action.id = 1
        mock_guardrail.execute_agent_action.return_value = (
            fake_action,
            {"outcome": "BLOCK", "execution_status": "NOT_EXECUTED"},
        )

        agent = AgentSimulator(mock_guardrail)
        action, result = agent.request_action(
            db_session,
            agent_id="test-agent",
            tool="delete_records",
            parameters={"record_count": 999},
        )

        # The guardrail MUST have been called exactly once with the right args
        mock_guardrail.execute_agent_action.assert_called_once_with(
            db_session,
            agent_id="test-agent",
            tool="delete_records",
            parameters={"record_count": 999},
        )

    def test_agent_has_no_direct_access_to_tool_executor(self):
        """
        Structural proof: AgentSimulator does not import or hold a reference
        to ToolExecutor.  Inspect the class's own namespace.
        """
        from agent import AgentSimulator
        import tools

        # AgentSimulator instance must not have _executor or equivalent
        from guardrail import GuardrailService
        from policy_engine import PolicyEngine

        # We need a real guardrail just to instantiate
        engine = PolicyEngine(ROOT / "policies" / "policy.yaml")
        guardrail = GuardrailService(engine)
        agent = AgentSimulator(guardrail)

        # The agent must NOT expose ToolExecutor
        assert not hasattr(agent, "_executor"), (
            "AgentSimulator must not hold a direct reference to ToolExecutor"
        )
        # And must not expose the tool registry
        assert not hasattr(agent, "_REGISTRY"), (
            "AgentSimulator must not expose a tool registry"
        )

    def test_http_agent_endpoint_always_routes_via_guardrail(self, client):
        """
        Integration proof: every HTTP request to the agent endpoint produces
        an AgentAction record, proving the guardrail was consulted.
        """
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        assert "action_id" in body
        # Verify it's persisted (guardrail ran)
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        assert status["decision"] in ("BLOCK", "REQUIRE_HITL", "LOG_AND_ALLOW")

    def test_block_decision_proves_guardrail_ran(self, client):
        """
        If the guardrail were bypassed, a BLOCK would not be enforced.
        Verify the BLOCK is enforced and the tool never executes.
        """
        with patch.object(_main_module._executor, "execute") as mock_exec:
            body = _agent_eval(client, "delete_records", {"record_count": 500})
        assert body["execution_status"] == "NOT_EXECUTED"
        mock_exec.assert_not_called()   # The guardrail blocked it first

    def test_guardrail_is_the_only_path_to_tool_execution(self, db_session):
        """
        Verify that calling ToolExecutor directly (bypassing the guardrail)
        would produce NO AgentAction record — proving records only exist when
        the guardrail ran.
        """
        from tools import ToolExecutor
        from models import AgentAction

        executor = ToolExecutor()
        # Call the tool directly (bypassing guardrail — simulating a bug/attack)
        result = executor.execute("delete_records", {"record_count": 5})
        assert result["success"] is True

        # No AgentAction should have been created
        count = db_session.query(AgentAction).count()
        assert count == 0, (
            "Direct ToolExecutor calls must not create AgentAction records "
            "(they bypass the guardrail and produce no audit trail)."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Action Status Endpoint — GET /api/v1/agent/actions/{action_id}
# ═══════════════════════════════════════════════════════════════════════════════

class TestActionStatusEndpoint:
    def test_status_returns_200(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        resp = client.get(f"/api/v1/agent/actions/{body['action_id']}")
        assert resp.status_code == 200

    def test_status_has_required_fields(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        required = {
            "action_id", "timestamp", "agent_id", "tool",
            "parameters", "decision", "execution_status",
        }
        for field in required:
            assert field in status, f"Status response missing field: '{field}'"

    def test_status_parameters_is_dict(self, client):
        body = _agent_eval(client, "delete_records", {"record_count": 5})
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        assert isinstance(status["parameters"], dict)

    def test_status_nonexistent_action_returns_404(self, client):
        resp = client.get("/api/v1/agent/actions/999999")
        assert resp.status_code == 404

    def test_hitl_status_transitions_from_pending_to_executed(self, client):
        """Full HITL lifecycle observable through the status endpoint."""
        action_id, approval_id = _create_hitl(client)

        # Before approval
        before = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert before["execution_status"] == "PENDING_APPROVAL"
        assert before["tool_result"] is None

        # After approval
        client.post(f"/api/v1/approvals/{approval_id}/approve")
        after = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert after["execution_status"] == "EXECUTED"
        assert after["tool_result"] is not None
        assert after["tool_result"]["success"] is True

    def test_hitl_status_transitions_from_pending_to_rejected(self, client):
        action_id, approval_id = _create_hitl(client)

        before = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert before["execution_status"] == "PENDING_APPROVAL"

        client.post(f"/api/v1/approvals/{approval_id}/reject")
        after = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert after["execution_status"] == "REJECTED"
        assert after["tool_result"] is None

    def test_original_decision_not_overwritten(self, client):
        """After approve, decision field must still say REQUIRE_HITL."""
        action_id, approval_id = _create_hitl(client)
        client.post(f"/api/v1/approvals/{approval_id}/approve")
        after = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert after["decision"] == "REQUIRE_HITL"


# ═══════════════════════════════════════════════════════════════════════════════
# Regression: Phase 2 endpoints still work unchanged
# ═══════════════════════════════════════════════════════════════════════════════

class TestRegressionPhase2:
    """Spot-check that Phase 2 behaviour is completely unaffected."""

    def test_health_still_200(self, client):
        assert client.get("/health").json()["status"] == "healthy"

    def test_phase2_evaluate_block_uses_old_status_strings(self, client):
        """Phase 2's /api/v1/actions/evaluate uses 'BLOCKED' (not 'NOT_EXECUTED')."""
        resp = client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "a1", "tool": "delete_records",
                  "parameters": {"record_count": 500}},
        )
        assert resp.status_code == 200
        assert resp.json()["outcome"] == "BLOCK"
        # The Phase 2 endpoint must NOT return Phase 3 status strings
        audit = client.get("/api/v1/audit").json()["logs"]
        blocked = [l for l in audit if l["tool"] == "delete_records"]
        assert any(l["execution_status"] == "BLOCKED" for l in blocked), (
            "Phase 2 /evaluate must still write 'BLOCKED' to audit_logs"
        )

    def test_phase2_evaluate_allow_still_works(self, client):
        resp = client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "a1", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        assert resp.json()["outcome"] == "LOG_AND_ALLOW"
        assert resp.json()["executed"] is True

    def test_phase2_hitl_pending_uses_old_status(self, client):
        """Phase 2's /evaluate still writes 'PENDING' to audit (not 'PENDING_APPROVAL')."""
        resp = client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "a1", "tool": "send_email",
                  "parameters": {"recipient_domain": "external.com"}},
        )
        assert resp.json()["outcome"] == "REQUIRE_HITL"
        audit = client.get("/api/v1/audit").json()["logs"]
        hitl_logs = [l for l in audit if l["tool"] == "send_email"]
        assert any(l["execution_status"] == "PENDING" for l in hitl_logs), (
            "Phase 2 /evaluate must still write 'PENDING' to audit_logs"
        )

    def test_phase2_audit_endpoint_returns_logs(self, client):
        client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "a1", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        audit = client.get("/api/v1/audit").json()
        assert audit["count"] >= 1

    def test_docs_still_accessible(self, client):
        resp = client.get("/docs")
        assert resp.status_code == 200

    def test_phase2_and_phase3_coexist_independently(self, client):
        """
        Phase 2 and Phase 3 endpoints can be called in the same test without
        cross-contamination — they write to different tables / status strings.
        """
        # Phase 2 call: writes to audit_logs with old status strings
        client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "a1", "tool": "delete_records",
                  "parameters": {"record_count": 500}},
        )
        # Phase 3 call: writes to agent_actions with new status strings
        body = _agent_eval(client, "delete_records", {"record_count": 500})

        # Phase 3 action uses NOT_EXECUTED
        assert body["execution_status"] == "NOT_EXECUTED"
        # Phase 2 audit still uses BLOCKED
        audit = client.get("/api/v1/audit").json()["logs"]
        assert any(l["execution_status"] == "BLOCKED" for l in audit)
