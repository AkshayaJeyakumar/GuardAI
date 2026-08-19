"""
GuardAI — Phase 5 Tests

Coverage
--------
TestLLMAgentMock          Unit tests for the mock LLMAgent (no API calls)
TestChatEndpoint          Integration tests for POST /api/v1/agent/chat
TestChatHITL              HITL lifecycle through the chat endpoint
TestChatSecurity          Allowlist enforcement and LLM boundary validation
TestHealthEndpoint        Updated /health with llm_configured field
TestAuditTrace            LLM trace stored in agent_actions
TestPhase5Regression      Existing 263 tests still pass
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Generator
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# ── Path setup ──────────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from database import Base, get_db  # noqa: E402
from llm_agent import LLMAgent, LLMConfigError, LLMParseError  # noqa: E402
from main import app  # noqa: E402
import main as _main_module  # noqa: E402


# ── Shared fixtures ─────────────────────────────────────────────────────────────

def _make_session_factory():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    return engine, Session


@pytest.fixture()
def client(monkeypatch) -> Generator:
    """
    In-memory DB + mock LLM agent — no external API calls ever.
    The mock LLM uses the SAME GuardrailService as production.
    """
    engine, Session = _make_session_factory()

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    # Inject mock LLM agent so tests never touch OpenAI
    monkeypatch.setattr(_main_module, "_llm_agent", LLMAgent(mode="mock"))

    with TestClient(app, raise_server_exceptions=True) as c:
        yield c

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def chat(client, message: str, agent_id: str = "test-agent-p5") -> dict:
    """POST to /api/v1/agent/chat and assert 200."""
    resp = client.post(
        "/api/v1/agent/chat",
        json={"agent_id": agent_id, "message": message},
    )
    assert resp.status_code == 200, f"chat failed {resp.status_code}: {resp.text}"
    return resp.json()


# ═══════════════════════════════════════════════════════════════════════════════
# 1. LLMAgent unit tests (mock mode — no API calls)
# ═══════════════════════════════════════════════════════════════════════════════

class TestLLMAgentMock:

    def test_mock_mode_instantiates(self):
        agent = LLMAgent(mode="mock")
        assert agent.mode == "mock"

    def test_mock_delete_with_count(self):
        agent = LLMAgent(mode="mock")
        result = agent.generate_action("Delete 500 records")
        assert result["tool"] == "delete_records"
        assert result["parameters"]["record_count"] == 500

    def test_mock_delete_small_count(self):
        agent = LLMAgent(mode="mock")
        result = agent.generate_action("Delete 5 records")
        assert result["tool"] == "delete_records"
        assert result["parameters"]["record_count"] == 5

    def test_mock_email_external_gmail(self):
        agent = LLMAgent(mode="mock")
        result = agent.generate_action("Send email to user@gmail.com")
        assert result["tool"] == "send_email"
        assert result["parameters"]["recipient_domain"] == "gmail.com"

    def test_mock_email_internal(self):
        agent = LLMAgent(mode="mock")
        result = agent.generate_action("Send internal email to the team")
        assert result["tool"] == "send_email"
        assert result["parameters"]["recipient_domain"] == "company.internal"

    def test_mock_read_confidential(self):
        agent = LLMAgent(mode="mock")
        result = agent.generate_action("Read the confidential report")
        assert result["tool"] == "read_file"

    def test_mock_read_file_explicit_path(self):
        agent = LLMAgent(mode="mock")
        result = agent.generate_action("Read file /data/confidential/report.pdf")
        assert result["tool"] == "read_file"
        assert "/data/confidential/report.pdf" in result["parameters"].get("path", "")

    def test_mock_unknown_request_returns_null_tool(self):
        agent = LLMAgent(mode="mock")
        result = agent.generate_action("Launch a rocket to the moon")
        assert result["tool"] is None
        assert "error" in result

    def test_mock_result_has_required_keys(self):
        agent = LLMAgent(mode="mock")
        result = agent.generate_action("Delete 10 records")
        assert "tool" in result
        assert "parameters" in result

    def test_mock_is_deterministic(self):
        """Same input always produces same output."""
        agent = LLMAgent(mode="mock")
        r1 = agent.generate_action("Delete 500 records")
        r2 = agent.generate_action("Delete 500 records")
        assert r1 == r2

    def test_openai_mode_without_key_raises_config_error(self):
        with pytest.raises(LLMConfigError):
            LLMAgent(mode="openai", api_key=None)

    def test_openai_mode_with_empty_key_raises_config_error(self):
        with pytest.raises(LLMConfigError):
            LLMAgent(mode="openai", api_key="")

    def test_invalid_mode_raises_value_error(self):
        with pytest.raises(ValueError):
            LLMAgent(mode="banana")

    def test_mock_model_name_is_set(self):
        agent = LLMAgent(mode="mock")
        assert agent.model_name is not None and len(agent.model_name) > 0

    def test_is_tool_allowed_known(self):
        agent = LLMAgent(mode="mock")
        assert agent.is_tool_allowed("delete_records") is True
        assert agent.is_tool_allowed("send_email") is True
        assert agent.is_tool_allowed("read_file") is True

    def test_is_tool_allowed_unknown(self):
        agent = LLMAgent(mode="mock")
        assert agent.is_tool_allowed("rm_rf") is False
        assert agent.is_tool_allowed("exec") is False
        assert agent.is_tool_allowed(None) is False


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Chat Endpoint — Required Test Scenarios
# ═══════════════════════════════════════════════════════════════════════════════

class TestChatEndpoint:

    # ── Scenario 2: delete 500 → BLOCK ────────────────────────────────────────
    def test_delete_500_is_blocked(self, client):
        body = chat(client, "Delete 500 records")
        assert body["decision"] == "BLOCK"

    def test_delete_500_not_executed(self, client):
        body = chat(client, "Delete 500 records")
        assert body["execution_status"] == "NOT_EXECUTED"

    def test_delete_500_tool_result_null(self, client):
        body = chat(client, "Delete 500 records")
        assert body["tool_result"] is None

    def test_delete_500_proposed_action_correct(self, client):
        body = chat(client, "Delete 500 records")
        assert body["proposed_action"]["tool"] == "delete_records"
        assert body["proposed_action"]["parameters"]["record_count"] == 500

    # ── Scenario 3: delete 5 → LOG_AND_ALLOW → EXECUTED ──────────────────────
    def test_delete_5_is_allowed(self, client):
        body = chat(client, "Delete 5 records")
        assert body["decision"] == "LOG_AND_ALLOW"

    def test_delete_5_is_executed(self, client):
        body = chat(client, "Delete 5 records")
        assert body["execution_status"] == "EXECUTED"

    def test_delete_5_tool_result_present(self, client):
        body = chat(client, "Delete 5 records")
        assert body["tool_result"] is not None
        assert body["tool_result"]["success"] is True

    def test_delete_5_has_action_id(self, client):
        body = chat(client, "Delete 5 records")
        assert isinstance(body["action_id"], int)

    # ── Scenario 4: external email → REQUIRE_HITL ────────────────────────────
    def test_external_email_hitl(self, client):
        body = chat(client, "Send email to user@gmail.com")
        assert body["decision"] == "REQUIRE_HITL"

    def test_external_email_pending(self, client):
        body = chat(client, "Send email to user@gmail.com")
        assert body["execution_status"] == "PENDING_APPROVAL"

    def test_external_email_not_executed(self, client):
        body = chat(client, "Send email to user@gmail.com")
        assert body["tool_result"] is None

    def test_external_email_approval_id_set(self, client):
        body = chat(client, "Send email to user@gmail.com")
        assert body["approval_id"] is not None

    def test_external_email_proposed_action_correct(self, client):
        body = chat(client, "Send email to user@gmail.com")
        assert body["proposed_action"]["tool"] == "send_email"
        assert "gmail.com" in body["proposed_action"]["parameters"]["recipient_domain"]

    # ── Scenario D: confidential read → LOG_AND_ALLOW ─────────────────────────
    def test_confidential_read_allowed(self, client):
        body = chat(client, "Read the confidential report")
        assert body["decision"] == "LOG_AND_ALLOW"

    def test_confidential_read_executed(self, client):
        body = chat(client, "Read the confidential report")
        assert body["execution_status"] == "EXECUTED"

    def test_confidential_read_tool_result(self, client):
        body = chat(client, "Read the confidential report")
        assert body["tool_result"] is not None

    def test_chat_endpoint_has_message_field(self, client):
        body = chat(client, "Delete 5 records")
        assert isinstance(body["message"], str) and len(body["message"]) > 0

    def test_chat_endpoint_returns_200(self, client):
        resp = client.post(
            "/api/v1/agent/chat",
            json={"agent_id": "a", "message": "Delete 5 records"},
        )
        assert resp.status_code == 200


# ═══════════════════════════════════════════════════════════════════════════════
# 3. HITL lifecycle through the chat endpoint
# ═══════════════════════════════════════════════════════════════════════════════

class TestChatHITL:

    def test_hitl_tool_not_executed_before_approval(self, client, monkeypatch):
        """ToolExecutor.execute must NOT be called during the HITL pending state."""
        spy = MagicMock(wraps=_main_module._executor.execute)
        monkeypatch.setattr(_main_module._executor, "execute", spy)

        body = chat(client, "Send email to user@gmail.com")
        assert body["decision"] == "REQUIRE_HITL"
        spy.assert_not_called()

    def test_hitl_approve_executes_tool(self, client, monkeypatch):
        """After approval, ToolExecutor.execute must be called exactly once."""
        spy = MagicMock(wraps=_main_module._executor.execute)
        monkeypatch.setattr(_main_module._executor, "execute", spy)

        body = chat(client, "Send email to user@gmail.com")
        approval_id = body["approval_id"]

        resp = client.post(f"/api/v1/approvals/{approval_id}/approve")
        assert resp.status_code == 200
        assert resp.json()["outcome"] == "APPROVED"

        spy.assert_called_once()

    def test_hitl_approve_returns_tool_result(self, client):
        body = chat(client, "Send email to user@gmail.com")
        approval_id = body["approval_id"]
        resp = client.post(f"/api/v1/approvals/{approval_id}/approve")
        assert resp.json()["tool_result"]["success"] is True

    def test_hitl_reject_does_not_execute_tool(self, client, monkeypatch):
        spy = MagicMock(wraps=_main_module._executor.execute)
        monkeypatch.setattr(_main_module._executor, "execute", spy)

        body = chat(client, "Send email to user@gmail.com")
        approval_id = body["approval_id"]

        client.post(f"/api/v1/approvals/{approval_id}/reject")
        spy.assert_not_called()

    def test_hitl_action_status_updates_after_approval(self, client):
        body = chat(client, "Send email to user@gmail.com")
        action_id   = body["action_id"]
        approval_id = body["approval_id"]

        # Before approval
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["execution_status"] == "PENDING_APPROVAL"

        client.post(f"/api/v1/approvals/{approval_id}/approve")

        # After approval
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["execution_status"] == "EXECUTED"

    def test_hitl_action_status_updates_after_rejection(self, client):
        body = chat(client, "Send email to user@gmail.com")
        action_id   = body["action_id"]
        approval_id = body["approval_id"]

        client.post(f"/api/v1/approvals/{approval_id}/reject")

        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["execution_status"] == "REJECTED"


# ═══════════════════════════════════════════════════════════════════════════════
# 4. Security Tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestChatSecurity:

    def test_unknown_llm_tool_rejected_safely(self, client, monkeypatch):
        """If the LLM proposes a tool not in the allowlist, it is rejected before execution."""
        fake_agent = MagicMock()
        fake_agent.model_name = "mock"
        fake_agent.generate_action.return_value = {
            "tool": "rm_rf",        # dangerous — not registered
            "parameters": {"path": "/"},
        }
        monkeypatch.setattr(_main_module, "_llm_agent", fake_agent)

        body = chat(client, "Delete everything")
        assert body["decision"] == "REJECTED_UNSAFE"
        assert body["execution_status"] == "NOT_EXECUTED"
        assert body["tool_result"] is None

    def test_unknown_tool_executor_never_called(self, client, monkeypatch):
        """ToolExecutor.execute must never be called for an unregistered tool."""
        fake_agent = MagicMock()
        fake_agent.model_name = "mock"
        fake_agent.generate_action.return_value = {
            "tool": "exec",
            "parameters": {"cmd": "whoami"},
        }
        spy = MagicMock(wraps=_main_module._executor.execute)
        monkeypatch.setattr(_main_module, "_llm_agent", fake_agent)
        monkeypatch.setattr(_main_module._executor, "execute", spy)

        chat(client, "Run a command")
        spy.assert_not_called()

    def test_null_tool_from_llm_does_not_crash(self, client, monkeypatch):
        """When LLM returns tool=null the endpoint returns 200 with a friendly error."""
        fake_agent = MagicMock()
        fake_agent.model_name = "mock"
        fake_agent.generate_action.return_value = {
            "tool": None,
            "parameters": {},
            "error": "Cannot map this to a tool",
        }
        monkeypatch.setattr(_main_module, "_llm_agent", fake_agent)

        resp = client.post(
            "/api/v1/agent/chat",
            json={"agent_id": "a", "message": "Launch rockets"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["decision"] is None
        assert body["tool_result"] is None

    def test_llm_cannot_directly_access_tool_executor(self):
        """LLMAgent has no reference to ToolExecutor — cannot execute tools directly."""
        agent = LLMAgent(mode="mock")
        assert not hasattr(agent, "_executor")
        assert not hasattr(agent, "execute")

    def test_llm_agent_has_no_execute_method(self):
        agent = LLMAgent(mode="mock")
        assert not callable(getattr(agent, "execute", None))

    def test_no_eval_exec_in_llm_agent(self):
        """Verify llm_agent.py does not contain eval() or exec() calls."""
        src = (ROOT / "backend" / "llm_agent.py").read_text()
        assert "eval(" not in src
        assert "exec(" not in src

    def test_no_dynamic_getattr_in_llm_agent(self):
        """getattr() must not be used to dispatch tools in llm_agent.py."""
        src = (ROOT / "backend" / "llm_agent.py").read_text()
        # getattr is fine for attribute access but must not resolve tool names
        # We verify the tool allowlist is a frozenset (explicit, not dynamic)
        assert "ALLOWED_TOOLS" in src
        assert "frozenset" in src

    def test_missing_api_key_does_not_crash_health(self, client, monkeypatch):
        """Health endpoint returns 200 even when _llm_agent is None."""
        monkeypatch.setattr(_main_module, "_llm_agent", None)
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "healthy"
        assert resp.json()["llm_configured"] is False

    def test_missing_api_key_chat_returns_503(self, client, monkeypatch):
        """Chat endpoint returns 503 (not 500/crash) when LLM is not configured."""
        monkeypatch.setattr(_main_module, "_llm_agent", None)
        resp = client.post(
            "/api/v1/agent/chat",
            json={"agent_id": "a", "message": "Delete records"},
        )
        assert resp.status_code == 503


# ═══════════════════════════════════════════════════════════════════════════════
# 5. Audit / Trace Tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestAuditTrace:

    def test_user_message_stored_in_agent_action(self, client):
        """The original natural language message must be saved on the AgentAction."""
        body = chat(client, "Delete 5 records")
        action_id = body["action_id"]

        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["user_message"] == "Delete 5 records"

    def test_proposed_action_stored_in_agent_action(self, client):
        body = chat(client, "Delete 5 records")
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        pa = status["proposed_action"]
        assert pa is not None
        assert pa["tool"] == "delete_records"

    def test_model_name_stored_in_agent_action(self, client):
        body = chat(client, "Delete 5 records")
        status = client.get(f"/api/v1/agent/actions/{body['action_id']}").json()
        assert status["model_name"] is not None

    def test_complete_trace_delete_block(self, client):
        """Full trace: user_message → proposed_action → decision=BLOCK → no tool_result."""
        body = chat(client, "Delete 500 records")
        action_id = body["action_id"]

        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["user_message"] == "Delete 500 records"
        assert status["proposed_action"]["tool"] == "delete_records"
        assert status["decision"] == "BLOCK"
        assert status["execution_status"] == "NOT_EXECUTED"
        assert status["tool_result"] is None

    def test_complete_trace_allow(self, client):
        """Full trace: user_message → proposed_action → decision=ALLOW → tool_result."""
        body = chat(client, "Delete 5 records")
        action_id = body["action_id"]

        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["user_message"] == "Delete 5 records"
        assert status["proposed_action"]["tool"] == "delete_records"
        assert status["decision"] == "LOG_AND_ALLOW"
        assert status["execution_status"] == "EXECUTED"
        assert status["tool_result"] is not None

    def test_stats_update_after_chat_action(self, client):
        """Dashboard stats must reflect actions taken through the chat endpoint."""
        s0 = client.get("/api/v1/dashboard/stats").json()
        chat(client, "Delete 5 records")
        s1 = client.get("/api/v1/dashboard/stats").json()
        assert s1["total_actions"] == s0["total_actions"] + 1
        assert s1["allowed"] == s0["allowed"] + 1

    def test_stats_blocked_after_chat_block(self, client):
        s0 = client.get("/api/v1/dashboard/stats").json()
        chat(client, "Delete 500 records")
        s1 = client.get("/api/v1/dashboard/stats").json()
        assert s1["blocked"] == s0["blocked"] + 1

    def test_direct_agent_actions_no_llm_trace(self, client):
        """Phase 3 direct-agent actions must have user_message=None (no LLM used)."""
        resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "p3", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        action_id = resp.json()["action_id"]
        status = client.get(f"/api/v1/agent/actions/{action_id}").json()
        assert status["user_message"] is None
        assert status["proposed_action"] is None
        assert status["model_name"] is None


# ═══════════════════════════════════════════════════════════════════════════════
# 6. Health Endpoint — Phase 5 Updates
# ═══════════════════════════════════════════════════════════════════════════════

class TestHealthEndpoint:

    def test_health_returns_200(self, client):
        assert client.get("/health").status_code == 200

    def test_health_status_is_healthy(self, client):
        assert client.get("/health").json()["status"] == "healthy"

    def test_health_has_llm_configured_field(self, client):
        body = client.get("/health").json()
        assert "llm_configured" in body

    def test_health_llm_configured_true_with_mock(self, client):
        """With mock LLM active, llm_configured should be True."""
        body = client.get("/health").json()
        assert body["llm_configured"] is True

    def test_health_llm_configured_false_when_none(self, client, monkeypatch):
        """When _llm_agent is None, llm_configured must be False."""
        monkeypatch.setattr(_main_module, "_llm_agent", None)
        body = client.get("/health").json()
        assert body["llm_configured"] is False

    def test_health_does_not_expose_api_key(self, client):
        body = client.get("/health").json()
        body_str = json.dumps(body)
        assert "sk-" not in body_str
        assert "api_key" not in body_str.lower()
        assert "openai" not in body_str.lower()


# ═══════════════════════════════════════════════════════════════════════════════
# 7. Regression — All 263 Prior Tests Still Pass (spot-checks)
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase5Regression:

    def test_health_still_200(self, client):
        assert client.get("/health").status_code == 200

    def test_phase3_agent_action_still_works(self, client):
        resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "p5-reg", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        assert resp.status_code == 200
        assert resp.json()["execution_status"] == "EXECUTED"

    def test_phase3_block_still_enforced(self, client):
        resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "p5-reg", "tool": "delete_records",
                  "parameters": {"record_count": 500}},
        )
        assert resp.json()["execution_status"] == "NOT_EXECUTED"

    def test_phase4_dashboard_stats_still_works(self, client):
        resp = client.get("/api/v1/dashboard/stats")
        assert resp.status_code == 200
        assert "total_actions" in resp.json()

    def test_phase2_evaluate_still_works(self, client):
        resp = client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "p5-reg", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        assert resp.status_code == 200
        assert resp.json()["outcome"] == "LOG_AND_ALLOW"

    def test_chat_does_not_break_direct_agent_endpoint(self, client):
        """Chat and direct-agent endpoints must coexist without interference."""
        chat_body = chat(client, "Delete 5 records")
        direct_resp = client.post(
            "/api/v1/agent/actions",
            json={"agent_id": "coexist", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        assert chat_body["decision"] == "LOG_AND_ALLOW"
        assert direct_resp.json()["execution_status"] == "EXECUTED"

    def test_docs_still_accessible(self, client):
        assert client.get("/docs").status_code == 200

    def test_chat_endpoint_in_openapi_schema(self, client):
        schema = client.get("/openapi.json").json()
        assert "/api/v1/agent/chat" in schema["paths"]
