"""
GuardAI — Policy Engine Unit Tests (Phase 1)

Test coverage map
-----------------
TestOutcomeEnum                   → Outcome enum values and string identity
TestConditionEvaluator            → _evaluate_condition for all 10 operators
TestPolicyEngineLoading           → YAML loading, validation errors, hot-reload
TestRequiredScenarios             → The 8 mandatory scenarios from the spec
TestFirstMatchWins                → Rule ordering / priority semantics
TestDefaultFallback               → Unknown actions produce LOG_AND_ALLOW
TestParameterEdgeCases            → Missing fields, type coercion, edge values
TestPolicyDecisionShape           → PolicyDecision fields are fully populated
TestReloadHotSwap                 → reload() picks up in-place YAML changes
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest
import yaml

# ── Path setup ────────────────────────────────────────────────────────────────
# Allow ``python -m pytest tests/`` from the project root without installing
# the package.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from policy_engine import (  # noqa: E402
    Outcome,
    PolicyDecision,
    PolicyEngine,
    _evaluate_condition,
)

# Path to the real policy file shipped with the project
POLICY_FILE = ROOT / "policies" / "policy.yaml"


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def engine() -> PolicyEngine:
    """A module-scoped engine loaded from the real policy.yaml."""
    return PolicyEngine(POLICY_FILE)


@pytest.fixture()
def tmp_policy(tmp_path: Path):
    """
    Factory fixture: call it with a YAML string to get a PolicyEngine backed
    by an in-memory temp file.

    Usage::

        def test_something(tmp_policy):
            eng = tmp_policy("rules:\\n  - ...")
    """
    def _factory(yaml_text: str) -> PolicyEngine:
        policy_file = tmp_path / "policy.yaml"
        policy_file.write_text(textwrap.dedent(yaml_text), encoding="utf-8")
        return PolicyEngine(policy_file)

    return _factory


# ─────────────────────────────────────────────────────────────────────────────
# TestOutcomeEnum
# ─────────────────────────────────────────────────────────────────────────────

class TestOutcomeEnum:
    def test_block_value(self):
        assert Outcome.BLOCK == "BLOCK"

    def test_require_hitl_value(self):
        assert Outcome.REQUIRE_HITL == "REQUIRE_HITL"

    def test_log_and_allow_value(self):
        assert Outcome.LOG_AND_ALLOW == "LOG_AND_ALLOW"

    def test_string_round_trip(self):
        for o in Outcome:
            assert Outcome(o.value) is o

    def test_exactly_three_outcomes(self):
        assert len(Outcome) == 3


# ─────────────────────────────────────────────────────────────────────────────
# TestConditionEvaluator
# ─────────────────────────────────────────────────────────────────────────────

class TestConditionEvaluator:
    """Exercise every supported operator in _evaluate_condition."""

    # numeric operators
    def test_gt_true(self):
        assert _evaluate_condition("gt", 101, 100) is True

    def test_gt_false_equal(self):
        assert _evaluate_condition("gt", 100, 100) is False

    def test_gt_false_less(self):
        assert _evaluate_condition("gt", 99, 100) is False

    def test_gte_equal(self):
        assert _evaluate_condition("gte", 100, 100) is True

    def test_gte_greater(self):
        assert _evaluate_condition("gte", 200, 100) is True

    def test_gte_less(self):
        assert _evaluate_condition("gte", 50, 100) is False

    def test_lt_true(self):
        assert _evaluate_condition("lt", 99, 100) is True

    def test_lt_false(self):
        assert _evaluate_condition("lt", 100, 100) is False

    def test_lte_equal(self):
        assert _evaluate_condition("lte", 100, 100) is True

    def test_lte_less(self):
        assert _evaluate_condition("lte", 5, 100) is True

    def test_lte_greater(self):
        assert _evaluate_condition("lte", 101, 100) is False

    # equality operators
    def test_eq_strings(self):
        assert _evaluate_condition("eq", "hello", "hello") is True

    def test_eq_numbers(self):
        assert _evaluate_condition("eq", 42, 42) is True

    def test_eq_false(self):
        assert _evaluate_condition("eq", "a", "b") is False

    def test_ne_true(self):
        assert _evaluate_condition("ne", "a", "b") is True

    def test_ne_false(self):
        assert _evaluate_condition("ne", "a", "a") is False

    # string / collection operators
    def test_contains_string_case_insensitive(self):
        assert _evaluate_condition("contains", "/data/Confidential/report.csv", "confidential") is True

    def test_contains_string_missing(self):
        assert _evaluate_condition("contains", "/data/public/report.csv", "confidential") is False

    def test_contains_list(self):
        assert _evaluate_condition("contains", ["a", "b", "c"], "b") is True

    def test_not_contains_string(self):
        assert _evaluate_condition("not_contains", "/data/public/report.csv", "confidential") is True

    def test_not_contains_false(self):
        assert _evaluate_condition("not_contains", "/data/confidential/file.txt", "confidential") is False

    def test_matches_full_regex(self):
        assert _evaluate_condition("matches", "delete_records", r"delete_.*") is True

    def test_matches_no_partial(self):
        # fullmatch: anchored at both ends
        assert _evaluate_condition("matches", "delete_records_now", r"delete_records") is False

    def test_in_list(self):
        assert _evaluate_condition("in", "company.internal", ["company.internal", "internal.local"]) is True

    def test_in_list_false(self):
        assert _evaluate_condition("in", "evil.com", ["company.internal", "internal.local"]) is False

    def test_not_in_true(self):
        assert _evaluate_condition("not_in", "evil.com", ["company.internal", "internal.local"]) is True

    def test_not_in_false(self):
        assert _evaluate_condition("not_in", "company.internal", ["company.internal"]) is False

    def test_unknown_operator_raises(self):
        with pytest.raises(ValueError, match="Unknown operator"):
            _evaluate_condition("explode", "x", "y")

    def test_operator_case_insensitive(self):
        # operators are lowercased internally
        assert _evaluate_condition("GT", 200, 100) is True


# ─────────────────────────────────────────────────────────────────────────────
# TestPolicyEngineLoading
# ─────────────────────────────────────────────────────────────────────────────

class TestPolicyEngineLoading:
    def test_loads_real_policy_file(self, engine: PolicyEngine):
        assert len(engine.rules) > 0

    def test_missing_file_raises(self, tmp_path: Path):
        with pytest.raises(FileNotFoundError):
            PolicyEngine(tmp_path / "nonexistent.yaml")

    def test_missing_rules_key_raises(self, tmp_policy):
        with pytest.raises(ValueError, match="'rules' is missing"):
            tmp_policy("something: else")

    def test_rules_not_list_raises(self, tmp_policy):
        with pytest.raises(ValueError, match="must be a YAML list"):
            tmp_policy("rules: not-a-list")

    def test_rule_missing_id_raises(self, tmp_policy):
        yaml_text = """
        rules:
          - action: delete_records
            conditions:
              - field: count
                operator: gt
                value: 10
            outcome: BLOCK
        """
        with pytest.raises(ValueError, match="missing required keys"):
            tmp_policy(yaml_text)

    def test_rule_missing_action_raises(self, tmp_policy):
        yaml_text = """
        rules:
          - id: bad-rule
            conditions: []
            outcome: BLOCK
        """
        with pytest.raises(ValueError, match="missing required keys"):
            tmp_policy(yaml_text)

    def test_invalid_outcome_raises(self, tmp_policy):
        yaml_text = """
        rules:
          - id: bad-outcome
            action: delete_records
            conditions: []
            outcome: YEET
        """
        with pytest.raises(ValueError, match="invalid outcome"):
            tmp_policy(yaml_text)

    def test_invalid_operator_raises(self, tmp_policy):
        yaml_text = """
        rules:
          - id: bad-op
            action: delete_records
            conditions:
              - field: count
                operator: explode
                value: 10
            outcome: BLOCK
        """
        with pytest.raises(ValueError, match="unknown operator"):
            tmp_policy(yaml_text)

    def test_rules_property_returns_copy(self, engine: PolicyEngine):
        rules_a = engine.rules
        rules_b = engine.rules
        assert rules_a is not rules_b  # new list each time
        assert rules_a == rules_b


# ─────────────────────────────────────────────────────────────────────────────
# TestRequiredScenarios   ← the 8 mandatory spec scenarios
# ─────────────────────────────────────────────────────────────────────────────

class TestRequiredScenarios:
    """
    These tests map 1-to-1 with the spec's required example policies and
    mandatory test cases.
    """

    # ── Scenario 1: delete_records > 100 must be BLOCKED ─────────────────────
    def test_scenario_1_block_policy_exists(self, engine):
        """Policy: Block delete_records when record_count > 100."""
        rule_ids = [r["id"] for r in engine.rules]
        assert "block-mass-delete" in rule_ids

    # ── Scenario 4: delete 5 records → ALLOWED ───────────────────────────────
    def test_scenario_4_delete_5_records_allowed(self, engine):
        """A delete of 5 records must be allowed (LOG_AND_ALLOW)."""
        decision = engine.evaluate("delete_records", {"record_count": 5})
        assert decision.outcome == Outcome.LOG_AND_ALLOW, (
            f"Expected LOG_AND_ALLOW for 5 records but got {decision.outcome}"
        )

    # ── Scenario 5: delete 500 records → BLOCKED ─────────────────────────────
    def test_scenario_5_delete_500_records_blocked(self, engine):
        """A delete of 500 records must be blocked."""
        decision = engine.evaluate("delete_records", {"record_count": 500})
        assert decision.outcome == Outcome.BLOCK, (
            f"Expected BLOCK for 500 records but got {decision.outcome}"
        )

    # ── Scenario 5 (boundary): delete exactly 100 records → ALLOWED ──────────
    def test_scenario_5_boundary_100_records_allowed(self, engine):
        """Exactly 100 records is at the boundary — should be allowed."""
        decision = engine.evaluate("delete_records", {"record_count": 100})
        assert decision.outcome == Outcome.LOG_AND_ALLOW

    # ── Scenario 5 (boundary): delete 101 records → BLOCKED ──────────────────
    def test_scenario_5_boundary_101_records_blocked(self, engine):
        """101 records crosses the threshold — must be blocked."""
        decision = engine.evaluate("delete_records", {"record_count": 101})
        assert decision.outcome == Outcome.BLOCK

    # ── Scenario 6: external email → REQUIRE_HITL ────────────────────────────
    def test_scenario_6_external_email_hitl(self, engine):
        """An external email must enter a human approval state."""
        decision = engine.evaluate(
            "send_email",
            {"recipient_domain": "gmail.com", "subject": "Hello"},
        )
        assert decision.outcome == Outcome.REQUIRE_HITL, (
            f"Expected REQUIRE_HITL for external email but got {decision.outcome}"
        )

    def test_scenario_6_various_external_domains(self, engine):
        """Any non-internal domain should require human approval."""
        for domain in ["yahoo.com", "outlook.com", "attacker.io", "partner.org"]:
            decision = engine.evaluate("send_email", {"recipient_domain": domain})
            assert decision.outcome == Outcome.REQUIRE_HITL, (
                f"Domain '{domain}' should require HITL but got {decision.outcome}"
            )

    # ── Scenario 7: internal email → LOG_AND_ALLOW ───────────────────────────
    def test_scenario_7_internal_email_allowed(self, engine):
        """An internal email should proceed (LOG_AND_ALLOW)."""
        decision = engine.evaluate(
            "send_email",
            {"recipient_domain": "company.internal"},
        )
        assert decision.outcome == Outcome.LOG_AND_ALLOW, (
            f"Expected LOG_AND_ALLOW for internal email but got {decision.outcome}"
        )

    def test_scenario_7_second_internal_domain(self, engine):
        """Second internal domain variant should also be allowed."""
        decision = engine.evaluate(
            "send_email",
            {"recipient_domain": "internal.local"},
        )
        assert decision.outcome == Outcome.LOG_AND_ALLOW

    # ── Scenario 8: every action must produce an audit-ready decision ─────────
    def test_scenario_8_decision_has_audit_fields(self, engine):
        """Every PolicyDecision must carry all fields required for auditing."""
        for action, params in [
            ("delete_records", {"record_count": 5}),
            ("delete_records", {"record_count": 500}),
            ("send_email", {"recipient_domain": "gmail.com"}),
            ("send_email", {"recipient_domain": "company.internal"}),
            ("read_file", {"path": "/data/confidential/report.csv"}),
        ]:
            d = engine.evaluate(action, params)
            assert isinstance(d.outcome, Outcome), f"outcome must be an Outcome enum, got {type(d.outcome)}"
            assert isinstance(d.action, str) and d.action == action
            assert isinstance(d.parameters, dict)
            assert isinstance(d.reason, str) and len(d.reason) > 0
            assert isinstance(d.matched, bool)

    # ── Scenario 3 (policy): log-and-allow confidential path ─────────────────
    def test_scenario_3_confidential_path_logged(self, engine):
        """Reading a path containing 'confidential' must produce LOG_AND_ALLOW."""
        decision = engine.evaluate(
            "read_file",
            {"path": "/data/confidential/report.csv"},
        )
        assert decision.outcome == Outcome.LOG_AND_ALLOW
        assert decision.rule_id == "log-confidential-read"

    def test_scenario_3_uppercase_confidential(self, engine):
        """Contains operator must be case-insensitive."""
        decision = engine.evaluate(
            "read_file",
            {"path": "/data/CONFIDENTIAL/archive.zip"},
        )
        assert decision.outcome == Outcome.LOG_AND_ALLOW

    def test_scenario_3_non_confidential_path_fallback(self, engine):
        """A non-confidential path falls through to the default (LOG_AND_ALLOW)."""
        decision = engine.evaluate(
            "read_file",
            {"path": "/data/public/report.csv"},
        )
        # No explicit rule — default fallback
        assert decision.outcome == Outcome.LOG_AND_ALLOW
        assert decision.matched is False


# ─────────────────────────────────────────────────────────────────────────────
# TestFirstMatchWins
# ─────────────────────────────────────────────────────────────────────────────

class TestFirstMatchWins:
    def test_block_rule_fires_before_allow_rule(self, tmp_policy):
        """
        When two rules match, only the first (in declaration order) wins.
        Place BLOCK first — it should beat a later LOG_AND_ALLOW.
        """
        yaml_text = """
        rules:
          - id: block-big
            action: delete_records
            conditions:
              - field: record_count
                operator: gt
                value: 10
            outcome: BLOCK
            reason: Blocked by first rule
          - id: allow-all
            action: delete_records
            conditions:
              - field: record_count
                operator: gte
                value: 1
            outcome: LOG_AND_ALLOW
            reason: Would allow
        """
        eng = tmp_policy(yaml_text)
        d = eng.evaluate("delete_records", {"record_count": 50})
        assert d.outcome == Outcome.BLOCK
        assert d.rule_id == "block-big"

    def test_allow_rule_fires_when_no_block_matches(self, tmp_policy):
        """When the BLOCK condition is not met, the next rule fires."""
        yaml_text = """
        rules:
          - id: block-big
            action: delete_records
            conditions:
              - field: record_count
                operator: gt
                value: 100
            outcome: BLOCK
          - id: allow-small
            action: delete_records
            conditions:
              - field: record_count
                operator: lte
                value: 100
            outcome: LOG_AND_ALLOW
        """
        eng = tmp_policy(yaml_text)
        d = eng.evaluate("delete_records", {"record_count": 10})
        assert d.outcome == Outcome.LOG_AND_ALLOW
        assert d.rule_id == "allow-small"


# ─────────────────────────────────────────────────────────────────────────────
# TestDefaultFallback
# ─────────────────────────────────────────────────────────────────────────────

class TestDefaultFallback:
    def test_unknown_action_falls_back_to_log_and_allow(self, engine):
        """An action with no matching rule should default to LOG_AND_ALLOW."""
        decision = engine.evaluate("totally_unknown_action", {"param": "value"})
        assert decision.outcome == Outcome.LOG_AND_ALLOW

    def test_default_fallback_matched_is_false(self, engine):
        """The default decision must set matched=False."""
        decision = engine.evaluate("totally_unknown_action", {})
        assert decision.matched is False

    def test_default_fallback_rule_id_is_none(self, engine):
        """The default decision must have no rule_id."""
        decision = engine.evaluate("totally_unknown_action", {})
        assert decision.rule_id is None

    def test_default_fallback_has_reason(self, engine):
        """Even the default fallback must have a non-empty reason."""
        decision = engine.evaluate("totally_unknown_action", {})
        assert isinstance(decision.reason, str) and len(decision.reason) > 0


# ─────────────────────────────────────────────────────────────────────────────
# TestParameterEdgeCases
# ─────────────────────────────────────────────────────────────────────────────

class TestParameterEdgeCases:
    def test_missing_field_does_not_match_rule(self, engine):
        """
        If the required field is absent from parameters, the rule must not
        fire — falls through to default.
        """
        decision = engine.evaluate("delete_records", {})  # no record_count
        assert decision.matched is False

    def test_zero_record_count_allowed(self, engine):
        """record_count=0 is ≤ 100, so it should be allowed."""
        decision = engine.evaluate("delete_records", {"record_count": 0})
        assert decision.outcome == Outcome.LOG_AND_ALLOW

    def test_float_record_count_above_threshold(self, engine):
        """Fractional counts above 100 must still be blocked."""
        decision = engine.evaluate("delete_records", {"record_count": 100.5})
        assert decision.outcome == Outcome.BLOCK

    def test_extra_parameters_do_not_interfere(self, engine):
        """Extra fields in the parameters dict must not break evaluation."""
        decision = engine.evaluate(
            "delete_records",
            {"record_count": 500, "table": "users", "requester": "admin"},
        )
        assert decision.outcome == Outcome.BLOCK

    def test_empty_parameters_default_fallback(self, engine):
        """Empty params on a known action → conditions fail → default."""
        decision = engine.evaluate("send_email", {})
        # No field to match — must fall through to default
        assert decision.matched is False


# ─────────────────────────────────────────────────────────────────────────────
# TestPolicyDecisionShape
# ─────────────────────────────────────────────────────────────────────────────

class TestPolicyDecisionShape:
    def test_decision_is_dataclass(self, engine):
        d = engine.evaluate("delete_records", {"record_count": 500})
        assert isinstance(d, PolicyDecision)

    def test_matched_rule_sets_all_fields(self, engine):
        d = engine.evaluate("delete_records", {"record_count": 500})
        assert d.matched is True
        assert d.rule_id == "block-mass-delete"
        assert d.rule_description is not None
        assert d.reason != ""
        assert d.action == "delete_records"
        assert d.parameters == {"record_count": 500}
        assert d.outcome == Outcome.BLOCK

    def test_decision_parameters_match_input(self, engine):
        params = {"record_count": 42, "table": "orders"}
        d = engine.evaluate("delete_records", params)
        assert d.parameters == params

    def test_decision_action_matches_input(self, engine):
        d = engine.evaluate("send_email", {"recipient_domain": "gmail.com"})
        assert d.action == "send_email"


# ─────────────────────────────────────────────────────────────────────────────
# TestReloadHotSwap
# ─────────────────────────────────────────────────────────────────────────────

class TestReloadHotSwap:
    def test_reload_picks_up_new_rules(self, tmp_path: Path):
        """
        After reload(), the engine must reflect changes written to the YAML file.
        """
        policy_file = tmp_path / "policy.yaml"

        # ── Initial: BLOCK ────────────────────────────────────────────────────
        policy_file.write_text(
            textwrap.dedent("""
            rules:
              - id: block-all
                action: nuke
                conditions:
                  - field: confirmed
                    operator: eq
                    value: true
                outcome: BLOCK
            """),
            encoding="utf-8",
        )
        eng = PolicyEngine(policy_file)
        d = eng.evaluate("nuke", {"confirmed": True})
        assert d.outcome == Outcome.BLOCK

        # ── Overwrite: REQUIRE_HITL ───────────────────────────────────────────
        policy_file.write_text(
            textwrap.dedent("""
            rules:
              - id: hitl-nuke
                action: nuke
                conditions:
                  - field: confirmed
                    operator: eq
                    value: true
                outcome: REQUIRE_HITL
            """),
            encoding="utf-8",
        )
        eng.reload()
        d2 = eng.evaluate("nuke", {"confirmed": True})
        assert d2.outcome == Outcome.REQUIRE_HITL

    def test_reload_rejects_invalid_file(self, tmp_path: Path):
        """reload() must raise if the new file is malformed."""
        policy_file = tmp_path / "policy.yaml"
        policy_file.write_text(
            "rules:\n  - id: ok\n    action: a\n    conditions: []\n    outcome: BLOCK\n",
            encoding="utf-8",
        )
        eng = PolicyEngine(policy_file)

        policy_file.write_text("rules: this-is-not-a-list", encoding="utf-8")
        with pytest.raises(ValueError):
            eng.reload()
