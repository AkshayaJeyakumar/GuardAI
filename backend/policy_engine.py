"""
GuardAI — Policy Engine (Phase 1)

Loads declarative rules from policies/policy.yaml and evaluates any
tool/action call to produce exactly one of three outcomes:

    BLOCK          – reject the action
    REQUIRE_HITL   – pause for human approval
    LOG_AND_ALLOW  – execute and write an audit record

Design decisions
----------------
- First-match-wins: rules are evaluated in declaration order; the first
  rule whose action and ALL conditions match wins.
- If no rule matches, the engine falls back to LOG_AND_ALLOW (safe default
  that still produces an audit record).
- Pure functions: PolicyEngine has no side-effects; it only returns a
  PolicyDecision dataclass. Audit writing / HITL queuing live in other
  layers so this module stays independently testable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import yaml


# ── Outcome enum ──────────────────────────────────────────────────────────────

class Outcome(str, Enum):
    BLOCK = "BLOCK"
    REQUIRE_HITL = "REQUIRE_HITL"
    LOG_AND_ALLOW = "LOG_AND_ALLOW"


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class PolicyDecision:
    outcome: Outcome
    rule_id: str | None         # None when the default fallback fires
    rule_description: str | None
    reason: str
    action: str
    parameters: dict[str, Any]
    matched: bool               # True when an explicit rule was found


# ── Internal helpers ──────────────────────────────────────────────────────────

def _evaluate_condition(operator: str, actual: Any, expected: Any) -> bool:
    """
    Evaluate a single condition.

    Parameters
    ----------
    operator : str
        One of: gt, gte, lt, lte, eq, ne, contains, not_contains,
                matches, in, not_in.
    actual :
        The value extracted from the action's parameters.
    expected :
        The threshold / reference value from the policy rule.

    Returns
    -------
    bool
        True when the condition is satisfied.

    Raises
    ------
    ValueError
        When an unrecognised operator is supplied (fast-fails at load-time
        during rule validation).
    """
    op = operator.lower()

    if op == "gt":
        return float(actual) > float(expected)
    if op == "gte":
        return float(actual) >= float(expected)
    if op == "lt":
        return float(actual) < float(expected)
    if op == "lte":
        return float(actual) <= float(expected)
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if op == "contains":
        if isinstance(actual, str):
            return str(expected).lower() in actual.lower()
        return expected in actual
    if op == "not_contains":
        if isinstance(actual, str):
            return str(expected).lower() not in actual.lower()
        return expected not in actual
    if op == "matches":
        return bool(re.fullmatch(str(expected), str(actual)))
    if op == "in":
        return actual in expected
    if op == "not_in":
        return actual not in expected

    raise ValueError(f"Unknown operator: '{operator}'")


def _conditions_match(conditions: list[dict], params: dict[str, Any]) -> bool:
    """
    Return True when every condition in the list is satisfied by *params*.

    A condition whose *field* is not present in *params* is treated as
    False (non-match), which is safe: the rule simply won't fire.
    """
    for cond in conditions:
        field_name: str = cond["field"]
        operator: str = cond["operator"]
        expected: Any = cond["value"]

        if field_name not in params:
            return False

        actual = params[field_name]
        try:
            if not _evaluate_condition(operator, actual, expected):
                return False
        except (TypeError, ValueError):
            return False

    return True


# ── Policy Engine ─────────────────────────────────────────────────────────────

class PolicyEngine:
    """
    Loads a YAML rule file and evaluates action requests against those rules.

    Usage
    -----
    >>> engine = PolicyEngine("policies/policy.yaml")
    >>> decision = engine.evaluate("delete_records", {"record_count": 500})
    >>> decision.outcome
    <Outcome.BLOCK: 'BLOCK'>
    """

    # Default outcome when no explicit rule matches
    _DEFAULT_OUTCOME = Outcome.LOG_AND_ALLOW
    _DEFAULT_REASON = (
        "No explicit policy rule matched this action. "
        "Defaulting to LOG_AND_ALLOW for audit purposes."
    )

    def __init__(self, policy_path: str | Path) -> None:
        self._path = Path(policy_path)
        self._rules: list[dict] = []
        self._load()

    # ── Loading ───────────────────────────────────────────────────────────────

    def _load(self) -> None:
        """Parse the YAML file and validate every rule."""
        if not self._path.exists():
            raise FileNotFoundError(
                f"Policy file not found: {self._path.resolve()}"
            )

        with self._path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)

        if not isinstance(data, dict) or "rules" not in data:
            raise ValueError(
                "Invalid policy file: top-level key 'rules' is missing."
            )

        raw_rules: list[dict] = data["rules"]
        if not isinstance(raw_rules, list):
            raise ValueError("'rules' must be a YAML list.")

        self._rules = []
        for idx, rule in enumerate(raw_rules):
            self._validate_rule(rule, idx)
            self._rules.append(rule)

    def _validate_rule(self, rule: dict, idx: int) -> None:
        """Raise ValueError for a structurally invalid rule."""
        required_top = {"id", "action", "conditions", "outcome"}
        missing = required_top - rule.keys()
        if missing:
            raise ValueError(
                f"Rule #{idx} is missing required keys: {missing}. Rule: {rule}"
            )

        try:
            Outcome(rule["outcome"])
        except ValueError:
            raise ValueError(
                f"Rule '{rule.get('id', idx)}' has an invalid outcome "
                f"'{rule['outcome']}'. Must be one of: "
                f"{[o.value for o in Outcome]}."
            )

        if not isinstance(rule["conditions"], list):
            raise ValueError(
                f"Rule '{rule['id']}': 'conditions' must be a list."
            )

        for cidx, cond in enumerate(rule["conditions"]):
            required_cond = {"field", "operator", "value"}
            missing_cond = required_cond - cond.keys()
            if missing_cond:
                raise ValueError(
                    f"Rule '{rule['id']}', condition #{cidx} is missing "
                    f"keys: {missing_cond}."
                )
            # Eagerly validate the operator by doing a dry-run with dummy values
            try:
                _evaluate_condition(cond["operator"], 0, 0)
            except ValueError:
                raise ValueError(
                    f"Rule '{rule['id']}', condition #{cidx}: "
                    f"unknown operator '{cond['operator']}'."
                )
            except TypeError:
                pass  # operator is valid; type mismatch with dummy values is OK

    # ── Evaluation ────────────────────────────────────────────────────────────

    def evaluate(
        self,
        action: str,
        parameters: dict[str, Any],
    ) -> PolicyDecision:
        """
        Evaluate *action* with *parameters* against all loaded rules.

        Returns the *first* matching PolicyDecision. If no rule matches,
        returns a LOG_AND_ALLOW decision (safe default).

        Parameters
        ----------
        action : str
            The name of the tool/action being requested
            (e.g. ``"delete_records"``).
        parameters : dict
            Key-value pairs that describe the action call
            (e.g. ``{"record_count": 500}``).
        """
        for rule in self._rules:
            if rule["action"] != action:
                continue  # wrong action — skip immediately

            if _conditions_match(rule["conditions"], parameters):
                return PolicyDecision(
                    outcome=Outcome(rule["outcome"]),
                    rule_id=rule["id"],
                    rule_description=rule.get("description"),
                    reason=rule.get("reason", rule["outcome"]),
                    action=action,
                    parameters=parameters,
                    matched=True,
                )

        # No rule matched — apply safe default
        return PolicyDecision(
            outcome=self._DEFAULT_OUTCOME,
            rule_id=None,
            rule_description=None,
            reason=self._DEFAULT_REASON,
            action=action,
            parameters=parameters,
            matched=False,
        )

    # ── Introspection ─────────────────────────────────────────────────────────

    @property
    def rules(self) -> list[dict]:
        """Return a shallow copy of the loaded rules (read-only view)."""
        return list(self._rules)

    def reload(self) -> None:
        """Re-read the policy file from disk (hot-reload support)."""
        self._load()
