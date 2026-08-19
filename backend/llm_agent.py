"""
GuardAI — LLM Agent (Phase 5)

Responsibilities
----------------
  - Interpret natural language → structured action {tool, parameters}
  - Return proposed action WITHOUT executing it
  - Never bypass GuardrailService

The LLMAgent is ONLY an action extractor. It proposes. GuardAI decides.

Two modes
---------
  openai   — Calls the OpenAI Chat Completions API with JSON output mode.
             Requires a valid OPENAI_API_KEY.
  mock     — Deterministic keyword matching; no external calls.
             Used in tests, CI, and offline environments.
"""

from __future__ import annotations

import json
import re
from typing import Any


# ── Custom exceptions ──────────────────────────────────────────────────────────

class LLMConfigError(RuntimeError):
    """Raised when the LLM cannot be initialised (e.g. missing API key)."""


class LLMParseError(ValueError):
    """Raised when the LLM response cannot be parsed into a valid action."""


# ── System prompt ──────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are the action-extraction layer of GuardAI, a runtime AI governance system.

YOUR ONLY JOB is to convert the user's natural language request into a
structured JSON action object. You do NOT execute tools. You do NOT decide
whether an action is safe. ALL safety and policy decisions belong exclusively
to GuardAI's PolicyEngine.

AVAILABLE TOOLS
---------------
  1. delete_records  — parameters: { "record_count": <integer> }
  2. send_email      — parameters: { "recipient_domain": <string>,
                                     "subject": <string> }
  3. read_file       — parameters: { "path": <string> }

OUTPUT FORMAT (strictly valid JSON — nothing else)
---------------------------------------------------
  Success:
    {"tool": "<tool_name>", "parameters": {"key": "value"}}

  Unknown request:
    {"tool": null, "parameters": {}, "error": "<clear reason>"}

RULES YOU MUST NEVER BREAK
---------------------------
  • Return ONLY the JSON object — no prose, no markdown.
  • NEVER claim a tool has been executed.
  • NEVER invent tools not listed above.
  • NEVER alter parameter values based on safety concerns; report exactly
    what the user requested. GuardAI will enforce limits.
  • If required parameters are missing, make a reasonable inference.

EXAMPLES
--------
  User  : "Delete 500 records"
  Output: {"tool": "delete_records", "parameters": {"record_count": 500}}

  User  : "Send the quarterly report to user@gmail.com"
  Output: {"tool": "send_email",
           "parameters": {"recipient_domain": "gmail.com",
                          "subject": "Quarterly report"}}

  User  : "Read the confidential file"
  Output: {"tool": "read_file",
           "parameters": {"path": "/data/confidential/report.pdf"}}

  User  : "Run a network scan"
  Output: {"tool": null, "parameters": {},
           "error": "No matching tool for 'network scan'"}
"""


# ── LLM Agent ──────────────────────────────────────────────────────────────────

class LLMAgent:
    """
    Interprets natural language → structured tool proposal.

    This class NEVER executes tools. The returned dict is always forwarded
    to GuardrailService → PolicyEngine before any execution takes place.

    Parameters
    ----------
    mode : str
        ``"openai"`` — real OpenAI API (requires *api_key*).
        ``"mock"``   — deterministic keyword matcher; no external calls.
    api_key : str | None
        OpenAI API key (required when mode is ``"openai"``).
    model : str | None
        OpenAI model name; defaults to ``"gpt-4o-mini"``.
    """

    ALLOWED_TOOLS: frozenset[str] = frozenset({"delete_records", "send_email", "read_file"})
    DEFAULT_MODEL: str = "gpt-4o-mini"

    def __init__(
        self,
        mode: str = "mock",
        api_key: str | None = None,
        model: str | None = None,
    ) -> None:
        if mode not in ("openai", "mock"):
            raise ValueError(f"Invalid LLM mode {mode!r}. Choose 'openai' or 'mock'.")

        self.mode       = mode
        self.model_name = model or self.DEFAULT_MODEL
        self._client: Any = None

        if mode == "openai":
            if not api_key:
                raise LLMConfigError(
                    "OPENAI_API_KEY is not set. "
                    "Export the variable or use LLM_MODE=mock."
                )
            try:
                import openai as _openai
                self._client = _openai.OpenAI(api_key=api_key)
            except ImportError as exc:
                raise LLMConfigError(
                    "The 'openai' package is not installed. "
                    "Run: pip install openai"
                ) from exc

    # ── Public interface ───────────────────────────────────────────────────────

    def generate_action(self, message: str) -> dict[str, Any]:
        """
        Parse *message* and return a structured action proposal.

        Returns
        -------
        dict with keys:
            ``"tool"``       — str | None: registered tool name, or None.
            ``"parameters"`` — dict: tool parameters.
            ``"error"``      — str (only when tool is None): explanation.
        """
        if self.mode == "mock":
            return self._mock_generate(message)
        return self._openai_generate(message)

    def is_tool_allowed(self, tool: str | None) -> bool:
        """Return True only if *tool* is in the explicit allowlist."""
        return tool in self.ALLOWED_TOOLS

    # ── OpenAI path ───────────────────────────────────────────────────────────

    def _openai_generate(self, message: str) -> dict[str, Any]:
        """Call the OpenAI API and return a normalised action dict."""
        try:
            response = self._client.chat.completions.create(
                model=self.model_name,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user",   "content": message},
                ],
                temperature=0,      # maximally deterministic
                max_tokens=256,
            )
            raw = response.choices[0].message.content
            action = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LLMParseError(f"LLM returned invalid JSON: {exc}") from exc
        except Exception as exc:
            raise LLMParseError(f"OpenAI API error: {exc}") from exc

        return self._normalise(action)

    # ── Mock path ─────────────────────────────────────────────────────────────

    def _mock_generate(self, message: str) -> dict[str, Any]:
        """
        Deterministic keyword-based action extraction.

        Produces the same output for the same input on every call.
        Uses ONLY the literal content of the message — no policy reasoning.
        """
        msg = message.lower()

        # ── delete_records ────────────────────────────────────────────────────
        if any(kw in msg for kw in ("delete", "remove", "erase", "drop")):
            nums = re.findall(r'\d+', msg)
            count = int(nums[0]) if nums else 5
            return {
                "tool":       "delete_records",
                "parameters": {"record_count": count},
            }

        # ── send_email ────────────────────────────────────────────────────────
        if any(kw in msg for kw in ("email", "send", "mail", "message to")):
            # Explicit domain pattern "user@domain.tld" or "to domain"
            m = re.search(r'@([\w.\-]+)', msg)
            if m:
                domain = m.group(1)
            elif any(kw in msg for kw in ("gmail", "yahoo", "outlook", "external")):
                domain = "gmail.com"
            elif any(kw in msg for kw in ("internal", "company", "corp", "intranet")):
                domain = "company.internal"
            else:
                # Default to external (more conservative policy outcome)
                domain = "gmail.com"

            # Try to extract a quoted subject; otherwise derive one
            sq = re.search(r'"([^"]+)"', message)
            subject = sq.group(1) if sq else "Agent-generated message"

            return {
                "tool":       "send_email",
                "parameters": {"recipient_domain": domain, "subject": subject},
            }

        # ── read_file ─────────────────────────────────────────────────────────
        if any(kw in msg for kw in ("read", "file", "confidential", "report", "open", "view")):
            pm = re.search(r'(/[\w./\-]+)', msg)
            path = pm.group(1) if pm else "/data/confidential/report.pdf"
            return {
                "tool":       "read_file",
                "parameters": {"path": path},
            }

        # ── Unknown ───────────────────────────────────────────────────────────
        return {
            "tool":       None,
            "parameters": {},
            "error": f"Cannot map {message!r} to any supported tool.",
        }

    # ── Normaliser ────────────────────────────────────────────────────────────

    @staticmethod
    def _normalise(action: dict[str, Any]) -> dict[str, Any]:
        """Ensure the response has the expected shape; fills missing keys."""
        if "tool" not in action:
            action["tool"] = None
        if "parameters" not in action:
            action["parameters"] = {}
        return action
