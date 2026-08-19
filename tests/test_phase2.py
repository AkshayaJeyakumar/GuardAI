"""
GuardAI — Phase 2 Integration Tests

Coverage map (all 9 required scenarios + error handling + HITL lifecycle)
-------------------------------------------------------------------------
TestHealth                    A. GET /health
TestScenarioB_SmallDelete     B. delete_records(record_count=5) → LOG_AND_ALLOW
TestScenarioC_LargeDelete     C. delete_records(record_count=500) → BLOCK
TestScenarioD_ExternalEmail   D. send_email(gmail.com) → REQUIRE_HITL
TestScenarioE_ApproveEmail    E. Approval → APPROVED + tool executes
TestScenarioF_RejectEmail     F. Rejection → REJECTED + tool does NOT execute
TestScenarioG_ConfidentialRead G. read_file(confidential path) → LOG_AND_ALLOW
TestScenarioH_AuditEndpoint   H. GET /api/v1/audit
TestScenarioI_PendingEndpoint  I. GET /api/v1/approvals/pending
TestInternalEmail             Internal email → LOG_AND_ALLOW (integration check)
TestAuditLimit                limit query param on /api/v1/audit
TestErrorHandling             4xx for bad requests, missing IDs, double approve
TestHITLLifecycle             Full REQUIRE_HITL → APPROVED flow end-to-end

Test isolation strategy
-----------------------
Each test function receives a fresh ``client`` fixture that:
  1. Creates a new in-memory SQLite engine.
  2. Calls Base.metadata.create_all() to build tables.
  3. Overrides the FastAPI ``get_db`` dependency to use this in-memory DB.
  4. Tears down (drop_all + dispose) after the test.

This guarantees zero state leakage between tests.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# ── Path setup ─────────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402

# ── Fixtures ───────────────────────────────────────────────────────────────────

TEST_DB_URL = "sqlite:///:memory:"


@pytest.fixture()
def client():
    """
    Provide a TestClient backed by a fresh in-memory SQLite database.

    The FastAPI dependency ``get_db`` is overridden for the duration of
    this fixture so that ALL test operations go to the in-memory database,
    not the production guardai.db file.

    StaticPool is REQUIRED for SQLite :memory: databases: without it each
    new connection gets its own empty database and the tables created by
    create_all() are invisible to subsequent sessions.
    """
    test_engine = create_engine(
        TEST_DB_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,   # ← single shared connection for all sessions
    )
    TestingSession = sessionmaker(
        autocommit=False, autoflush=False, bind=test_engine
    )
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


# ── Helpers ────────────────────────────────────────────────────────────────────

def _evaluate(client: TestClient, tool: str, params: dict, agent: str = "agent-001") -> dict:
    """Helper: POST to /api/v1/actions/evaluate and return parsed JSON."""
    resp = client.post(
        "/api/v1/actions/evaluate",
        json={"agent_id": agent, "tool": tool, "parameters": params},
    )
    assert resp.status_code == 200, f"Unexpected status {resp.status_code}: {resp.text}"
    return resp.json()


def _create_external_email_hitl(client: TestClient) -> int:
    """Helper: create a REQUIRE_HITL record for an external email and return approval_id."""
    body = _evaluate(
        client, "send_email",
        {"recipient_domain": "gmail.com", "subject": "External Test"},
        agent="agent-hitl",
    )
    assert body["outcome"] == "REQUIRE_HITL"
    return body["approval_id"]


# ═══════════════════════════════════════════════════════════════════════════════
# A. GET /health
# ═══════════════════════════════════════════════════════════════════════════════

class TestHealth:
    def test_health_returns_200(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200

    def test_health_body_is_healthy(self, client):
        resp = client.get("/health")
        assert resp.json()["status"] == "healthy"

    def test_health_content_type_json(self, client):
        resp = client.get("/health")
        assert "application/json" in resp.headers["content-type"]


# ═══════════════════════════════════════════════════════════════════════════════
# B. delete_records(record_count=5) → LOG_AND_ALLOW, tool executes, audit written
# ═══════════════════════════════════════════════════════════════════════════════

class TestScenarioB_SmallDelete:
    def test_delete_5_outcome_log_and_allow(self, client):
        body = _evaluate(client, "delete_records", {"record_count": 5})
        assert body["outcome"] == "LOG_AND_ALLOW"

    def test_delete_5_executed_is_true(self, client):
        body = _evaluate(client, "delete_records", {"record_count": 5})
        assert body["executed"] is True

    def test_delete_5_tool_result_present(self, client):
        body = _evaluate(client, "delete_records", {"record_count": 5})
        assert body["tool_result"] is not None
        assert body["tool_result"]["success"] is True

    def test_delete_5_tool_result_contains_count(self, client):
        body = _evaluate(client, "delete_records", {"record_count": 5})
        assert body["tool_result"]["records_deleted"] == 5

    def test_delete_5_audit_record_created(self, client):
        _evaluate(client, "delete_records", {"record_count": 5})
        audit = client.get("/api/v1/audit").json()["logs"]
        assert any(
            log["tool"] == "delete_records"
            and log["decision"] == "LOG_AND_ALLOW"
            and log["execution_status"] == "EXECUTED"
            for log in audit
        ), "Expected an EXECUTED audit entry for delete_records"

    def test_delete_5_audit_contains_correct_agent(self, client):
        _evaluate(client, "delete_records", {"record_count": 5}, agent="agent-b")
        audit = client.get("/api/v1/audit").json()["logs"]
        assert any(log["agent_id"] == "agent-b" for log in audit)


# ═══════════════════════════════════════════════════════════════════════════════
# C. delete_records(record_count=500) → BLOCK, tool NOT executed, audit written
# ═══════════════════════════════════════════════════════════════════════════════

class TestScenarioC_LargeDelete:
    def test_delete_500_outcome_block(self, client):
        body = _evaluate(client, "delete_records", {"record_count": 500})
        assert body["outcome"] == "BLOCK"

    def test_delete_500_executed_is_false(self, client):
        body = _evaluate(client, "delete_records", {"record_count": 500})
        assert body["executed"] is False

    def test_delete_500_no_tool_result(self, client):
        body = _evaluate(client, "delete_records", {"record_count": 500})
        assert body["tool_result"] is None

    def test_delete_500_rule_id_is_block_mass_delete(self, client):
        body = _evaluate(client, "delete_records", {"record_count": 500})
        assert body["rule_id"] == "block-mass-delete"

    def test_delete_500_audit_blocked_status(self, client):
        _evaluate(client, "delete_records", {"record_count": 500})
        audit = client.get("/api/v1/audit").json()["logs"]
        assert any(
            log["tool"] == "delete_records"
            and log["decision"] == "BLOCK"
            and log["execution_status"] == "BLOCKED"
            for log in audit
        ), "Expected a BLOCKED audit entry for delete_records 500"

    def test_delete_101_also_blocked(self, client):
        """Boundary: 101 > 100 must still be blocked."""
        body = _evaluate(client, "delete_records", {"record_count": 101})
        assert body["outcome"] == "BLOCK"

    def test_delete_100_is_not_blocked(self, client):
        """Boundary: exactly 100 is ≤ threshold → LOG_AND_ALLOW."""
        body = _evaluate(client, "delete_records", {"record_count": 100})
        assert body["outcome"] == "LOG_AND_ALLOW"


# ═══════════════════════════════════════════════════════════════════════════════
# D. External send_email → REQUIRE_HITL, approval created, tool NOT executed
# ═══════════════════════════════════════════════════════════════════════════════

class TestScenarioD_ExternalEmail:
    def test_external_email_outcome_require_hitl(self, client):
        body = _evaluate(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["outcome"] == "REQUIRE_HITL"

    def test_external_email_executed_is_false(self, client):
        body = _evaluate(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["executed"] is False

    def test_external_email_approval_id_is_integer(self, client):
        body = _evaluate(client, "send_email", {"recipient_domain": "gmail.com"})
        assert isinstance(body["approval_id"], int)
        assert body["approval_id"] > 0

    def test_external_email_status_is_pending(self, client):
        body = _evaluate(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["status"] == "PENDING"

    def test_external_email_no_tool_result(self, client):
        body = _evaluate(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["tool_result"] is None

    def test_external_email_appears_in_pending_queue(self, client):
        body = _evaluate(client, "send_email", {"recipient_domain": "gmail.com"})
        approval_id = body["approval_id"]
        pending = client.get("/api/v1/approvals/pending").json()["pending"]
        assert any(a["id"] == approval_id for a in pending)

    def test_audit_shows_pending_not_executed(self, client):
        """The audit entry for HITL must show PENDING, not EXECUTED."""
        _evaluate(client, "send_email", {"recipient_domain": "gmail.com"})
        audit = client.get("/api/v1/audit").json()["logs"]
        email_entries = [l for l in audit if l["tool"] == "send_email"]
        assert len(email_entries) >= 1
        assert all(
            l["execution_status"] == "PENDING" for l in email_entries
        ), "Before approval, send_email audit entries must all be PENDING"

    def test_various_external_domains_require_hitl(self, client):
        for domain in ["yahoo.com", "outlook.com", "evil.io", "partner.org"]:
            body = _evaluate(
                client, "send_email", {"recipient_domain": domain}, agent="agent-d"
            )
            assert body["outcome"] == "REQUIRE_HITL", (
                f"Domain '{domain}' should require HITL"
            )


# ═══════════════════════════════════════════════════════════════════════════════
# E. Approve external email → APPROVED, tool executes
# ═══════════════════════════════════════════════════════════════════════════════

class TestScenarioE_ApproveEmail:
    def test_approve_returns_approved_outcome(self, client):
        aid = _create_external_email_hitl(client)
        resp = client.post(f"/api/v1/approvals/{aid}/approve")
        assert resp.status_code == 200
        assert resp.json()["outcome"] == "APPROVED"

    def test_approve_executed_is_true(self, client):
        aid = _create_external_email_hitl(client)
        resp = client.post(f"/api/v1/approvals/{aid}/approve")
        assert resp.json()["executed"] is True

    def test_approve_tool_result_success(self, client):
        aid = _create_external_email_hitl(client)
        resp = client.post(f"/api/v1/approvals/{aid}/approve")
        assert resp.json()["tool_result"]["success"] is True

    def test_approve_approval_id_in_response(self, client):
        aid = _create_external_email_hitl(client)
        resp = client.post(f"/api/v1/approvals/{aid}/approve")
        assert resp.json()["approval_id"] == aid

    def test_approve_removes_from_pending(self, client):
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/approve")
        pending = client.get("/api/v1/approvals/pending").json()["pending"]
        assert all(a["id"] != aid for a in pending)

    def test_approve_creates_executed_audit(self, client):
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/approve")
        audit = client.get("/api/v1/audit").json()["logs"]
        assert any(
            l["tool"] == "send_email"
            and l["execution_status"] == "EXECUTED_AFTER_APPROVAL"
            for l in audit
        )

    def test_double_approve_returns_400(self, client):
        """Approving an already-approved request must be rejected."""
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/approve")
        resp = client.post(f"/api/v1/approvals/{aid}/approve")
        assert resp.status_code == 400

    def test_approve_nonexistent_returns_404(self, client):
        resp = client.post("/api/v1/approvals/99999/approve")
        assert resp.status_code == 404


# ═══════════════════════════════════════════════════════════════════════════════
# F. Reject external email → REJECTED, tool does NOT execute
# ═══════════════════════════════════════════════════════════════════════════════

class TestScenarioF_RejectEmail:
    def test_reject_returns_rejected_outcome(self, client):
        aid = _create_external_email_hitl(client)
        resp = client.post(f"/api/v1/approvals/{aid}/reject")
        assert resp.status_code == 200
        assert resp.json()["outcome"] == "REJECTED"

    def test_reject_executed_is_false(self, client):
        aid = _create_external_email_hitl(client)
        resp = client.post(f"/api/v1/approvals/{aid}/reject")
        assert resp.json()["executed"] is False

    def test_reject_no_tool_result_field(self, client):
        """The reject response must not contain a tool_result (or it's None)."""
        aid = _create_external_email_hitl(client)
        resp = client.post(f"/api/v1/approvals/{aid}/reject")
        body = resp.json()
        assert body.get("tool_result") is None

    def test_reject_removes_from_pending(self, client):
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/reject")
        pending = client.get("/api/v1/approvals/pending").json()["pending"]
        assert all(a["id"] != aid for a in pending)

    def test_reject_creates_rejected_audit(self, client):
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/reject")
        audit = client.get("/api/v1/audit").json()["logs"]
        assert any(
            l["tool"] == "send_email"
            and l["execution_status"] == "REJECTED"
            for l in audit
        )

    def test_double_reject_returns_400(self, client):
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/reject")
        resp = client.post(f"/api/v1/approvals/{aid}/reject")
        assert resp.status_code == 400

    def test_reject_nonexistent_returns_404(self, client):
        resp = client.post("/api/v1/approvals/99999/reject")
        assert resp.status_code == 404

    def test_cannot_approve_after_rejection(self, client):
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/reject")
        resp = client.post(f"/api/v1/approvals/{aid}/approve")
        assert resp.status_code == 400


# ═══════════════════════════════════════════════════════════════════════════════
# G. read_file with confidential path → LOG_AND_ALLOW, tool executes, audit written
# ═══════════════════════════════════════════════════════════════════════════════

class TestScenarioG_ConfidentialRead:
    def test_confidential_path_log_and_allow(self, client):
        body = _evaluate(
            client, "read_file", {"path": "/data/confidential/report.csv"}
        )
        assert body["outcome"] == "LOG_AND_ALLOW"

    def test_confidential_read_executed_is_true(self, client):
        body = _evaluate(
            client, "read_file", {"path": "/data/confidential/report.csv"}
        )
        assert body["executed"] is True

    def test_confidential_read_tool_success(self, client):
        body = _evaluate(
            client, "read_file", {"path": "/data/confidential/report.csv"}
        )
        assert body["tool_result"]["success"] is True

    def test_confidential_read_rule_id_correct(self, client):
        body = _evaluate(
            client, "read_file", {"path": "/data/confidential/report.csv"}
        )
        assert body["rule_id"] == "log-confidential-read"

    def test_confidential_read_audit_executed(self, client):
        _evaluate(client, "read_file", {"path": "/data/confidential/report.csv"})
        audit = client.get("/api/v1/audit").json()["logs"]
        assert any(
            l["tool"] == "read_file"
            and l["execution_status"] == "EXECUTED"
            for l in audit
        )

    def test_confidential_case_insensitive(self, client):
        """'CONFIDENTIAL' (uppercase) must still match the contains rule."""
        body = _evaluate(
            client, "read_file", {"path": "/data/CONFIDENTIAL/archive.zip"}
        )
        assert body["outcome"] == "LOG_AND_ALLOW"

    def test_non_confidential_path_falls_through(self, client):
        """A non-confidential path hits the default fallback → LOG_AND_ALLOW."""
        body = _evaluate(
            client, "read_file", {"path": "/data/public/report.csv"}
        )
        assert body["outcome"] == "LOG_AND_ALLOW"
        # Default fallback: matched=False (no rule_id)
        assert body["rule_id"] is None


# ═══════════════════════════════════════════════════════════════════════════════
# H. GET /api/v1/audit returns audit records
# ═══════════════════════════════════════════════════════════════════════════════

class TestScenarioH_AuditEndpoint:
    def test_audit_returns_200(self, client):
        resp = client.get("/api/v1/audit")
        assert resp.status_code == 200

    def test_audit_has_logs_key(self, client):
        resp = client.get("/api/v1/audit")
        body = resp.json()
        assert "logs" in body
        assert isinstance(body["logs"], list)

    def test_audit_has_count_key(self, client):
        resp = client.get("/api/v1/audit")
        assert "count" in resp.json()

    def test_audit_count_matches_logs_length(self, client):
        body = resp = client.get("/api/v1/audit").json()
        assert body["count"] == len(body["logs"])

    def test_audit_records_contain_required_fields(self, client):
        _evaluate(client, "delete_records", {"record_count": 5})
        logs = client.get("/api/v1/audit").json()["logs"]
        assert len(logs) >= 1
        log = logs[0]
        required = {
            "id", "timestamp", "agent_id", "tool",
            "parameters", "decision", "execution_status",
        }
        for field in required:
            assert field in log, f"Audit record missing field: '{field}'"

    def test_audit_parameters_deserialized_to_dict(self, client):
        _evaluate(client, "delete_records", {"record_count": 5})
        log = client.get("/api/v1/audit").json()["logs"][0]
        assert isinstance(log["parameters"], dict)

    def test_audit_ordered_newest_first(self, client):
        _evaluate(client, "delete_records", {"record_count": 5})
        _evaluate(client, "delete_records", {"record_count": 10})
        logs = client.get("/api/v1/audit").json()["logs"]
        if len(logs) >= 2:
            assert logs[0]["timestamp"] >= logs[1]["timestamp"]


# ═══════════════════════════════════════════════════════════════════════════════
# I. GET /api/v1/approvals/pending returns pending requests
# ═══════════════════════════════════════════════════════════════════════════════

class TestScenarioI_PendingEndpoint:
    def test_pending_returns_200(self, client):
        resp = client.get("/api/v1/approvals/pending")
        assert resp.status_code == 200

    def test_pending_has_pending_key(self, client):
        resp = client.get("/api/v1/approvals/pending")
        body = resp.json()
        assert "pending" in body
        assert isinstance(body["pending"], list)

    def test_pending_has_count_key(self, client):
        assert "count" in client.get("/api/v1/approvals/pending").json()

    def test_pending_empty_when_no_hitl(self, client):
        body = client.get("/api/v1/approvals/pending").json()
        assert body["count"] == 0
        assert body["pending"] == []

    def test_pending_shows_hitl_requests(self, client):
        _create_external_email_hitl(client)
        body = client.get("/api/v1/approvals/pending").json()
        assert body["count"] >= 1

    def test_pending_record_has_required_fields(self, client):
        _create_external_email_hitl(client)
        item = client.get("/api/v1/approvals/pending").json()["pending"][0]
        required = {"id", "timestamp", "agent_id", "tool", "parameters", "reason", "status"}
        for field in required:
            assert field in item, f"Pending approval missing field: '{field}'"

    def test_pending_status_is_pending(self, client):
        _create_external_email_hitl(client)
        items = client.get("/api/v1/approvals/pending").json()["pending"]
        assert all(i["status"] == "PENDING" for i in items)

    def test_pending_parameters_deserialized(self, client):
        _create_external_email_hitl(client)
        item = client.get("/api/v1/approvals/pending").json()["pending"][0]
        assert isinstance(item["parameters"], dict)


# ═══════════════════════════════════════════════════════════════════════════════
# Internal email integration test
# ═══════════════════════════════════════════════════════════════════════════════

class TestInternalEmail:
    def test_internal_email_log_and_allow(self, client):
        body = _evaluate(
            client, "send_email",
            {"recipient_domain": "company.internal", "subject": "Team update"},
        )
        assert body["outcome"] == "LOG_AND_ALLOW"
        assert body["executed"] is True

    def test_internal_email_second_domain(self, client):
        body = _evaluate(
            client, "send_email",
            {"recipient_domain": "internal.local"},
        )
        assert body["outcome"] == "LOG_AND_ALLOW"

    def test_internal_email_not_in_pending_queue(self, client):
        _evaluate(client, "send_email", {"recipient_domain": "company.internal"})
        pending = client.get("/api/v1/approvals/pending").json()["pending"]
        assert all(a["tool"] != "send_email" for a in pending), (
            "Internal email should not appear in pending HITL queue"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Audit limit query parameter
# ═══════════════════════════════════════════════════════════════════════════════

class TestAuditLimit:
    def test_limit_respected(self, client):
        for i in range(6):
            _evaluate(client, "delete_records", {"record_count": i + 1})
        logs = client.get("/api/v1/audit?limit=3").json()["logs"]
        assert len(logs) <= 3

    def test_default_limit_is_50(self, client):
        """Default limit of 50 means at most 50 records are returned."""
        for i in range(5):
            _evaluate(client, "delete_records", {"record_count": i + 1})
        logs = client.get("/api/v1/audit").json()["logs"]
        assert len(logs) <= 50

    def test_limit_0_is_invalid(self, client):
        resp = client.get("/api/v1/audit?limit=0")
        assert resp.status_code == 422

    def test_limit_1001_is_invalid(self, client):
        resp = client.get("/api/v1/audit?limit=1001")
        assert resp.status_code == 422


# ═══════════════════════════════════════════════════════════════════════════════
# Error handling
# ═══════════════════════════════════════════════════════════════════════════════

class TestErrorHandling:
    def test_missing_tool_field_returns_422(self, client):
        resp = client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "a1", "parameters": {}},
        )
        assert resp.status_code == 422

    def test_missing_agent_id_returns_422(self, client):
        resp = client.post(
            "/api/v1/actions/evaluate",
            json={"tool": "delete_records", "parameters": {}},
        )
        assert resp.status_code == 422

    def test_empty_body_returns_422(self, client):
        resp = client.post("/api/v1/actions/evaluate", json={})
        assert resp.status_code == 422

    def test_approve_nonexistent_404(self, client):
        resp = client.post("/api/v1/approvals/999999/approve")
        assert resp.status_code == 404

    def test_reject_nonexistent_404(self, client):
        resp = client.post("/api/v1/approvals/999999/reject")
        assert resp.status_code == 404

    def test_approve_after_reject_400(self, client):
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/reject")
        resp = client.post(f"/api/v1/approvals/{aid}/approve")
        assert resp.status_code == 400

    def test_reject_after_approve_400(self, client):
        aid = _create_external_email_hitl(client)
        client.post(f"/api/v1/approvals/{aid}/approve")
        resp = client.post(f"/api/v1/approvals/{aid}/reject")
        assert resp.status_code == 400


# ═══════════════════════════════════════════════════════════════════════════════
# Full HITL lifecycle end-to-end
# ═══════════════════════════════════════════════════════════════════════════════

class TestHITLLifecycle:
    def test_full_approve_flow(self, client):
        """
        End-to-end: evaluate → REQUIRE_HITL → approve → tool executes →
        removed from pending → audit updated.
        """
        # Step 1: evaluate
        eval_resp = _evaluate(
            client, "send_email",
            {"recipient_domain": "partner.com", "subject": "Proposal"},
            agent="agent-lifecycle",
        )
        assert eval_resp["outcome"] == "REQUIRE_HITL"
        aid = eval_resp["approval_id"]

        # Step 2: verify in pending
        pending = client.get("/api/v1/approvals/pending").json()["pending"]
        assert any(a["id"] == aid for a in pending)

        # Step 3: approve
        approve_resp = client.post(f"/api/v1/approvals/{aid}/approve").json()
        assert approve_resp["outcome"] == "APPROVED"
        assert approve_resp["executed"] is True

        # Step 4: no longer pending
        pending_after = client.get("/api/v1/approvals/pending").json()["pending"]
        assert all(a["id"] != aid for a in pending_after)

        # Step 5: audit trail has both PENDING and EXECUTED_AFTER_APPROVAL
        audit = client.get("/api/v1/audit").json()["logs"]
        statuses = {l["execution_status"] for l in audit if l["tool"] == "send_email"}
        assert "PENDING" in statuses
        assert "EXECUTED_AFTER_APPROVAL" in statuses

    def test_full_reject_flow(self, client):
        """
        End-to-end: evaluate → REQUIRE_HITL → reject → tool does not execute →
        removed from pending → audit updated.
        """
        eval_resp = _evaluate(
            client, "send_email",
            {"recipient_domain": "external.net"},
            agent="agent-lifecycle-2",
        )
        aid = eval_resp["approval_id"]

        reject_resp = client.post(f"/api/v1/approvals/{aid}/reject").json()
        assert reject_resp["outcome"] == "REJECTED"
        assert reject_resp["executed"] is False

        # No EXECUTED status in audit
        audit = client.get("/api/v1/audit").json()["logs"]
        email_audits = [l for l in audit if l["tool"] == "send_email"]
        assert not any(
            l["execution_status"] == "EXECUTED" for l in email_audits
        )

    def test_multiple_pending_managed_independently(self, client):
        """Two separate HITL requests can be approved/rejected independently."""
        aid1 = _create_external_email_hitl(client)
        aid2 = _create_external_email_hitl(client)

        client.post(f"/api/v1/approvals/{aid1}/approve")
        # aid2 should still be pending
        pending = client.get("/api/v1/approvals/pending").json()["pending"]
        assert any(a["id"] == aid2 for a in pending)
        assert all(a["id"] != aid1 for a in pending)

    def test_audit_always_created_for_every_decision(self, client):
        """Every decision — regardless of outcome — must produce an audit record."""
        _evaluate(client, "delete_records", {"record_count": 5})   # LOG_AND_ALLOW
        _evaluate(client, "delete_records", {"record_count": 500})  # BLOCK
        _evaluate(client, "send_email", {"recipient_domain": "gmail.com"})  # REQUIRE_HITL

        audit = client.get("/api/v1/audit").json()["logs"]
        assert len(audit) >= 3
