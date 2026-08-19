"""
GuardAI — Phase 4 Tests

Coverage
--------
TestDashboardStats        6 required scenarios for GET /api/v1/dashboard/stats
TestDashboardRoutes       Smoke-checks for root route and static serving
TestPhase4Regression      Verify all Phase 1-3 endpoints still work unchanged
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
from main import app               # noqa: E402


# ── Shared fixture ─────────────────────────────────────────────────────────────

@pytest.fixture()
def client():
    """Fresh in-memory SQLite with StaticPool — isolated per test."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app, raise_server_exceptions=True) as c:
        yield c

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


# ── Helpers ────────────────────────────────────────────────────────────────────

def agent_post(client, tool, params, agent="test-p4"):
    """POST to the Phase 3 agent endpoint and assert 200."""
    resp = client.post(
        "/api/v1/agent/actions",
        json={"agent_id": agent, "tool": tool, "parameters": params},
    )
    assert resp.status_code == 200, f"{resp.status_code}: {resp.text}"
    return resp.json()


def stats(client):
    """GET /api/v1/dashboard/stats and return the JSON body."""
    resp = client.get("/api/v1/dashboard/stats")
    assert resp.status_code == 200, f"Stats failed: {resp.status_code} {resp.text}"
    return resp.json()


# ═══════════════════════════════════════════════════════════════════════════════
# 1. GET /api/v1/dashboard/stats — 6 required scenarios
# ═══════════════════════════════════════════════════════════════════════════════

class TestDashboardStats:

    # ── Scenario 1: Empty database ────────────────────────────────────────────
    def test_stats_empty_db_returns_200(self, client):
        resp = client.get("/api/v1/dashboard/stats")
        assert resp.status_code == 200

    def test_stats_empty_db_all_zeros(self, client):
        """With no agent actions in the DB every counter must be zero."""
        s = stats(client)
        assert s["total_actions"] == 0
        assert s["allowed"]       == 0
        assert s["blocked"]       == 0
        assert s["pending_hitl"]  == 0
        assert s["rejected"]      == 0

    def test_stats_has_required_keys(self, client):
        s = stats(client)
        for key in ("total_actions", "allowed", "blocked", "pending_hitl", "rejected"):
            assert key in s, f"Missing key: {key}"

    # ── Scenario 2: After LOG_AND_ALLOW action ────────────────────────────────
    def test_stats_after_allow_total_increments(self, client):
        agent_post(client, "delete_records", {"record_count": 5})
        s = stats(client)
        assert s["total_actions"] == 1

    def test_stats_after_allow_allowed_increments(self, client):
        agent_post(client, "delete_records", {"record_count": 5})
        s = stats(client)
        assert s["allowed"] == 1

    def test_stats_after_allow_others_stay_zero(self, client):
        agent_post(client, "delete_records", {"record_count": 5})
        s = stats(client)
        assert s["blocked"]     == 0
        assert s["pending_hitl"] == 0
        assert s["rejected"]    == 0

    # ── Scenario 3: After BLOCK action ───────────────────────────────────────
    def test_stats_after_block_total_increments(self, client):
        agent_post(client, "delete_records", {"record_count": 500})
        s = stats(client)
        assert s["total_actions"] == 1

    def test_stats_after_block_blocked_increments(self, client):
        agent_post(client, "delete_records", {"record_count": 500})
        s = stats(client)
        assert s["blocked"] == 1

    def test_stats_after_block_allowed_stays_zero(self, client):
        agent_post(client, "delete_records", {"record_count": 500})
        s = stats(client)
        assert s["allowed"] == 0

    # ── Scenario 4: After REQUIRE_HITL (pending) ──────────────────────────────
    def test_stats_pending_hitl_total_increments(self, client):
        agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        s = stats(client)
        assert s["total_actions"] == 1

    def test_stats_pending_hitl_count_increments(self, client):
        agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        s = stats(client)
        assert s["pending_hitl"] == 1

    def test_stats_pending_hitl_allowed_and_blocked_zero(self, client):
        agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        s = stats(client)
        assert s["allowed"]  == 0
        assert s["blocked"]  == 0
        assert s["rejected"] == 0

    # ── Scenario 5: After HITL approval ──────────────────────────────────────
    def test_stats_after_approval_pending_decrements(self, client):
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        client.post(f"/api/v1/approvals/{body['approval_id']}/approve")
        s = stats(client)
        assert s["pending_hitl"] == 0

    def test_stats_after_approval_allowed_increments(self, client):
        """After approval the action transitions to EXECUTED → allowed count rises."""
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        client.post(f"/api/v1/approvals/{body['approval_id']}/approve")
        s = stats(client)
        assert s["allowed"] == 1

    def test_stats_after_approval_rejected_stays_zero(self, client):
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        client.post(f"/api/v1/approvals/{body['approval_id']}/approve")
        s = stats(client)
        assert s["rejected"] == 0

    def test_stats_after_approval_total_unchanged(self, client):
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        client.post(f"/api/v1/approvals/{body['approval_id']}/approve")
        s = stats(client)
        assert s["total_actions"] == 1   # same row, just updated status

    # ── Scenario 6: After HITL rejection ─────────────────────────────────────
    def test_stats_after_rejection_pending_decrements(self, client):
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        client.post(f"/api/v1/approvals/{body['approval_id']}/reject")
        s = stats(client)
        assert s["pending_hitl"] == 0

    def test_stats_after_rejection_rejected_increments(self, client):
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        client.post(f"/api/v1/approvals/{body['approval_id']}/reject")
        s = stats(client)
        assert s["rejected"] == 1

    def test_stats_after_rejection_allowed_stays_zero(self, client):
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        client.post(f"/api/v1/approvals/{body['approval_id']}/reject")
        s = stats(client)
        assert s["allowed"] == 0

    def test_stats_after_rejection_total_unchanged(self, client):
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        client.post(f"/api/v1/approvals/{body['approval_id']}/reject")
        s = stats(client)
        assert s["total_actions"] == 1

    # ── Mixed scenario: multiple actions ──────────────────────────────────────
    def test_stats_mixed_multiple_actions(self, client):
        """Verify all counters are correct after a mix of outcomes."""
        agent_post(client, "delete_records", {"record_count": 5})      # ALLOW → EXECUTED
        agent_post(client, "delete_records", {"record_count": 500})     # BLOCK → NOT_EXECUTED
        b = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})  # HITL → PENDING
        agent_post(client, "read_file", {"path": "/data/confidential/report.pdf"})  # ALLOW → EXECUTED

        s = stats(client)
        assert s["total_actions"] == 4
        assert s["allowed"]       == 2   # delete(5) + read_file
        assert s["blocked"]       == 1
        assert s["pending_hitl"]  == 1
        assert s["rejected"]      == 0

    def test_stats_counters_sum_to_total(self, client):
        """allowed + blocked + pending_hitl + rejected ≤ total (FAILED gap is possible)."""
        agent_post(client, "delete_records", {"record_count": 5})
        agent_post(client, "delete_records", {"record_count": 500})
        agent_post(client, "send_email", {"recipient_domain": "gmail.com"})

        s = stats(client)
        partial_sum = s["allowed"] + s["blocked"] + s["pending_hitl"] + s["rejected"]
        assert partial_sum <= s["total_actions"]


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Dashboard Route Smoke Tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestDashboardRoutes:

    def test_root_returns_200(self, client):
        """GET / must return 200 — either the dashboard or the fallback HTML."""
        resp = client.get("/")
        assert resp.status_code == 200

    def test_stats_endpoint_returns_200_empty(self, client):
        resp = client.get("/api/v1/dashboard/stats")
        assert resp.status_code == 200

    def test_stats_endpoint_json_shape(self, client):
        body = client.get("/api/v1/dashboard/stats").json()
        assert isinstance(body["total_actions"], int)
        assert isinstance(body["allowed"],       int)
        assert isinstance(body["blocked"],       int)
        assert isinstance(body["pending_hitl"],  int)
        assert isinstance(body["rejected"],      int)

    def test_stats_is_live_not_cached(self, client):
        """Two sequential calls return different values after new actions."""
        s1 = stats(client)
        agent_post(client, "delete_records", {"record_count": 5})
        s2 = stats(client)
        assert s2["total_actions"] == s1["total_actions"] + 1

    def test_stats_in_openapi_schema(self, client):
        """The stats endpoint must appear in the OpenAPI schema."""
        schema = client.get("/openapi.json").json()
        paths = schema.get("paths", {})
        assert "/api/v1/dashboard/stats" in paths


# ═══════════════════════════════════════════════════════════════════════════════
# 3. Phase 4 Regression — existing 228 tests still green
#    (spot-checks to verify nothing broke)
# ═══════════════════════════════════════════════════════════════════════════════

class TestPhase4Regression:

    def test_health_still_returns_healthy(self, client):
        assert client.get("/health").json()["status"] == "healthy"

    def test_phase2_evaluate_still_works(self, client):
        resp = client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "p4-reg", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        assert resp.status_code == 200
        assert resp.json()["outcome"] == "LOG_AND_ALLOW"

    def test_phase3_agent_action_still_works(self, client):
        body = agent_post(client, "delete_records", {"record_count": 5})
        assert body["execution_status"] == "EXECUTED"

    def test_phase3_block_still_enforced(self, client):
        body = agent_post(client, "delete_records", {"record_count": 500})
        assert body["execution_status"] == "NOT_EXECUTED"

    def test_phase3_hitl_lifecycle_still_works(self, client):
        body = agent_post(client, "send_email", {"recipient_domain": "gmail.com"})
        assert body["execution_status"] == "PENDING_APPROVAL"
        resp = client.post(f"/api/v1/approvals/{body['approval_id']}/approve")
        assert resp.json()["outcome"] == "APPROVED"

    def test_docs_still_accessible(self, client):
        assert client.get("/docs").status_code == 200

    def test_audit_endpoint_still_works(self, client):
        # Phase 2 /evaluate writes to audit_logs (the table the /audit endpoint reads)
        client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "p4-reg", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        body = client.get("/api/v1/audit").json()
        assert body["count"] >= 1


    def test_phase4_stats_independent_of_phase2_evaluate(self, client):
        """
        Phase 2 /evaluate writes to audit_logs (not agent_actions).
        Stats count only agent_actions, so Phase 2 calls must NOT affect stats.
        """
        # Phase 2 direct evaluation (does NOT create an AgentAction)
        client.post(
            "/api/v1/actions/evaluate",
            json={"agent_id": "p2", "tool": "delete_records",
                  "parameters": {"record_count": 5}},
        )
        s = stats(client)
        assert s["total_actions"] == 0   # Phase 2 path doesn't touch agent_actions

        # Now Phase 3 call — SHOULD affect stats
        agent_post(client, "delete_records", {"record_count": 5})
        s2 = stats(client)
        assert s2["total_actions"] == 1
