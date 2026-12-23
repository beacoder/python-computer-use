"""Stable error codes and next-step hints, shared by the MCP server and the CLI."""

from __future__ import annotations

from python_computer_use.providers.base import (
    AmbiguousElementError,
    ElementDisabledError,
    ElementNotFoundError,
    NotForegroundError,
    OperationCancelled,
    OutcomeUnknownError,
    ProviderError,
    ProviderUnavailableError,
    SearchCapError,
    StaleRefError,
    WaitTimeout,
    WindowNotFoundError,
)

HINTS = {
    "stale_ref": "re-observe (or find) and use a fresh ref",
    "ambiguous": "narrow the locator (automation_id, exact name) or pick a ref from observe",
    "search_cap": "search deeper (max_depth/max_elements) or start from a closer ref",
    "not_found": "observe again; the element or window may have changed",
    "disabled": "finish the step that enables it, or wait for enabled",
    "unknown_window": "run list_windows and use a current window_id",
    "not_foreground": "activate_window, then retry",
    "timeout": "observe to see the current state, then wait longer or change the plan",
    "invalid_argument": "fix the parameters named in the message",
    "unsupported": "use another action (e.g. keyboard or coordinates)",
    "cancelled": "the call was cancelled",
    "outcome_unknown": "the action may have happened: observe first, do not repeat it blindly",
    "provider_error": "retry once; if it fails again, observe and change the plan",
    "unavailable": "desktop automation is not available here; retrying will not help",
}


def error_code(exc: BaseException) -> str:
    """Classify *exc*; order matters (subclasses first)."""
    if isinstance(exc, OperationCancelled):
        return "cancelled"
    if isinstance(exc, OutcomeUnknownError):
        return "outcome_unknown"
    if isinstance(exc, StaleRefError):
        return "stale_ref"
    if isinstance(exc, AmbiguousElementError):
        return "ambiguous"
    if isinstance(exc, SearchCapError):
        return "search_cap"
    if isinstance(exc, WaitTimeout):
        return "timeout"
    if isinstance(exc, ElementDisabledError):
        return "disabled"
    if isinstance(exc, NotForegroundError):
        return "not_foreground"
    if isinstance(exc, WindowNotFoundError):
        return "unknown_window"
    if isinstance(exc, ElementNotFoundError):
        return "not_found"
    if isinstance(exc, LookupError):
        # Locator.find_one raises LookupError for both outcomes.
        return "ambiguous" if str(exc).startswith("Ambiguous") else "not_found"
    if isinstance(exc, NotImplementedError):
        return "unsupported"
    if isinstance(exc, ValueError | TypeError):
        return "invalid_argument"
    if isinstance(exc, ProviderUnavailableError):
        return "unavailable"
    if isinstance(exc, ProviderError):
        return "provider_error"
    return "internal"


def describe(exc: BaseException) -> str:
    """``[code] Type: message Next: hint`` for a model or a terminal to act on."""
    code = error_code(exc)
    text = f"[{code}] {type(exc).__name__}: {exc}"
    hint = HINTS.get(code)
    return f"{text} Next: {hint}." if hint else text
