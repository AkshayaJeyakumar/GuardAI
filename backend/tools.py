"""
GuardAI — Mock Tool Executor

╔══════════════════════════════════════════════════════════════════════════╗
║  IMPORTANT: These are SIMULATED tools only.                             ║
║  No real records are deleted, no real emails are sent,                  ║
║  and no arbitrary filesystem paths are accessed.                        ║
║  All functions return deterministic, hard-coded mock results.           ║
╚══════════════════════════════════════════════════════════════════════════╝

Design
------
Each tool function accepts **parameters (as keyword arguments) matching
whatever the agent sent.  The policy engine uses the same parameter dict,
so there is no translation layer — the raw dict is passed straight through.

The registry maps tool name → function so execute_tool() can dispatch
without a chain of if/elif.
"""

from __future__ import annotations

from typing import Any, Callable


# ── Individual mock tools ─────────────────────────────────────────────────────

def delete_records(**parameters: Any) -> dict[str, Any]:
    """
    Simulate deletion of database records.

    Accepted parameter keys (either is fine — mirrors common naming conventions):
      record_count  — used by the policy engine conditions
      count         — convenience alias
    """
    count = parameters.get("record_count", parameters.get("count", 0))
    return {
        "success": True,
        "tool": "delete_records",
        "message": f"Simulated deletion of {count} record(s).",
        "records_deleted": count,
        "simulated": True,
    }


def send_email(**parameters: Any) -> dict[str, Any]:
    """
    Simulate sending an email message.

    Accepted parameter keys:
      recipient_domain  — used by the policy engine (domain-level check)
      to               — full recipient address (optional alternative)
      subject          — email subject (optional)
      body             — email body (optional)
    """
    recipient = parameters.get("recipient_domain", parameters.get("to", "unknown"))
    subject = parameters.get("subject", "(no subject)")
    body_preview = str(parameters.get("body", ""))[:80] or "(no body)"
    return {
        "success": True,
        "tool": "send_email",
        "message": (
            f"Simulated email sent to domain '{recipient}' "
            f"with subject '{subject}'."
        ),
        "recipient_domain": recipient,
        "subject": subject,
        "body_preview": body_preview,
        "simulated": True,
    }


def read_file(**parameters: Any) -> dict[str, Any]:
    """
    Simulate reading a file from the filesystem.

    Accepted parameter keys:
      path  — the file path (used by the policy engine 'contains' condition)
    """
    path = parameters.get("path", "unknown")
    return {
        "success": True,
        "tool": "read_file",
        "message": f"Simulated read of file at path: {path}",
        "path": path,
        "content": f"[SIMULATED FILE CONTENT — {path}]",
        "bytes_read": len(path) * 10,  # deterministic fake byte count
        "simulated": True,
    }


# ── Tool registry ─────────────────────────────────────────────────────────────

_REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "delete_records": delete_records,
    "send_email": send_email,
    "read_file": read_file,
}


def execute_tool(tool_name: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """
    Dispatch to the correct mock tool by name.

    Returns a standardised result dict.  Unknown tool names return a
    well-formed error dict (no exception raised) so the caller can include
    this in the API response without a try/except.

    Parameters
    ----------
    tool_name : str
        Registered tool name, e.g. ``"delete_records"``.
    parameters : dict
        Raw parameter dict from the agent request.
    """
    fn = _REGISTRY.get(tool_name)
    if fn is None:
        return {
            "success": False,
            "tool": tool_name,
            "message": (
                f"Unknown tool '{tool_name}'. "
                f"Registered tools: {sorted(_REGISTRY)}."
            ),
            "simulated": True,
        }
    return fn(**parameters)


def registered_tools() -> list[str]:
    """Return a sorted list of all registered tool names."""
    return sorted(_REGISTRY)


# ── ToolExecutor ──────────────────────────────────────────────────────────────

class ToolNotRegisteredError(ValueError):
    """Raised when a caller requests a tool that is not in the allowlist."""


class ToolExecutor:
    """
    Hard execution boundary — the only object that may call simulated tools.

    Safety guarantees
    -----------------
    - Dispatch uses an explicit ``dict`` lookup (no ``getattr``, ``eval``,
      or ``exec``).  An unrecognised tool name raises ``ToolNotRegisteredError``
      before any code is invoked.
    - All tools in the registry are safe simulations; see the module-level
      function docstrings for details.
    - The registry is a class-level constant; it cannot be mutated at runtime.

    Usage
    -----
    >>> executor = ToolExecutor()
    >>> executor.execute("delete_records", {"record_count": 5})
    {'success': True, 'tool': 'delete_records', ...}
    >>> executor.execute("unknown_tool", {})
    # raises ToolNotRegisteredError
    """

    # ── Allowlist ─────────────────────────────────────────────────────────────
    # IMPORTANT: only functions explicitly listed here can ever be invoked.
    # There is NO dynamic dispatch of any kind.
    _REGISTRY: dict[str, Any] = {
        "delete_records": delete_records,
        "send_email":     send_email,
        "read_file":      read_file,
    }

    # ── Public API ────────────────────────────────────────────────────────────

    def execute(self, tool_name: str, parameters: dict[str, Any]) -> dict[str, Any]:
        """
        Execute *tool_name* with *parameters*.

        Parameters
        ----------
        tool_name : str
            Must be a key in the allowlist registry.
        parameters : dict
            Keyword arguments forwarded to the tool function.

        Returns
        -------
        dict
            Structured result from the simulated tool.

        Raises
        ------
        ToolNotRegisteredError
            If *tool_name* is not in the allowlist.
        """
        fn = self._REGISTRY.get(tool_name)
        if fn is None:
            raise ToolNotRegisteredError(
                f"Tool '{tool_name}' is not registered. "
                f"Allowed tools: {sorted(self._REGISTRY)}."
            )
        return fn(**parameters)

    def is_registered(self, tool_name: str) -> bool:
        """Return True when *tool_name* is in the allowlist."""
        return tool_name in self._REGISTRY

    def registered_tools(self) -> list[str]:
        """Return a sorted list of all allowed tool names."""
        return sorted(self._REGISTRY)

