"""``Window.batch``: step validation and execution."""

from __future__ import annotations

import contextlib
import difflib
import math
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from python_computer_use.core.errors import error_code
from python_computer_use.core.handle import ElementHandle
from python_computer_use.core.locator import DEEP_MAX_DEPTH, DEEP_MAX_ELEMENTS, Locator
from python_computer_use.core.types import MOUSE_METHODS, Element, Point
from python_computer_use.providers.base import (
    ElementDisabledError,
    ElementNotFoundError,
    NotForegroundError,
    OperationCancelled,
    ProviderError,
    SearchCapError,
    StaleRefError,
    WaitTimeout,
    WindowNotFoundError,
)

if TYPE_CHECKING:
    from python_computer_use.core.desktop import Window

_DEEP_BUDGET = {"max_depth": DEEP_MAX_DEPTH, "max_elements": DEEP_MAX_ELEMENTS}

_BATCH_ELEMENT_ACTIONS = frozenset(
    {
        "click_element",
        "set_value",
        "get_value",
        "toggle",
        "select",
        "expand",
        "collapse",
        "scroll_into_view",
    }
)
_BATCH_INPUT_ACTIONS = frozenset(
    {
        "type_text",
        "keypress",
        "hotkey",
        "click",
        "double_click",
        "right_click",
        "scroll",
        "drag",
    }
)
_BATCH_WAIT_ACTIONS = frozenset(
    {
        "wait_for_element",
        "wait_for_hidden",
        "wait_for_enabled",
        "wait_for_state",
        "wait_for_state_change",
        "wait_for_value",
        "wait_for_stable",
        "wait_for_active",
    }
)
_BATCH_OBSERVE_ACTIONS = frozenset({"screenshot", "observe"})
_BATCH_VERIFY_ACTIONS = frozenset(
    {"verify_value", "verify_state", "verify_visible", "verify_focus"}
)
# View-only: scrolls until a locator matches.
_BATCH_SEARCH_ACTIONS = frozenset({"scroll_until"})
# Steps bounded by their own timeout (no step_timeout warning).
_BATCH_BOUNDED_ACTIONS = _BATCH_WAIT_ACTIONS | _BATCH_SEARCH_ACTIONS
# Keys that may hold a "$name" capture.
_CAPTURE_KEYS = ("ref", "parent_ref", "container")
# 'when' guard: {"exists": locator, "timeout": s}, or "$name".
_WHEN_KEYS = frozenset({"exists", "timeout"})
WHEN_DEFAULT_TIMEOUT = 0.5
# Deliberate skips, not left over by a failure.
_GUARD_SKIPS = frozenset({"condition_not_met", "capture_unavailable"})
_SCROLL_UNTIL_DEFAULTS = {"dy": -3, "max_scrolls": 20, "settle": 0.2, "timeout": 10.0}
_CAPTURE_REF = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
# Actions that mutate UI state; their effect cannot be undone.
_BATCH_SIDE_EFFECT_ACTIONS = frozenset(
    {
        "click_element",
        "set_value",
        "toggle",
        "select",
        "expand",
        "collapse",
        "type_text",
        "keypress",
        "hotkey",
        "click",
        "double_click",
        "right_click",
        "drag",
    }
)
_BATCH_ALL_ACTIONS = (
    _BATCH_ELEMENT_ACTIONS
    | _BATCH_INPUT_ACTIONS
    | _BATCH_WAIT_ACTIONS
    | _BATCH_OBSERVE_ACTIONS
    | _BATCH_VERIFY_ACTIONS
    | _BATCH_SEARCH_ACTIONS
)
_BATCH_REQUIRED: dict[str, frozenset[str]] = {
    "set_value": frozenset({"value"}),
    "type_text": frozenset({"text"}),
    "keypress": frozenset({"key"}),
    "hotkey": frozenset({"keys"}),
    "click": frozenset({"x", "y"}),
    "double_click": frozenset({"x", "y"}),
    "right_click": frozenset({"x", "y"}),
    "scroll": frozenset({"x", "y"}),
    "drag": frozenset({"start_x", "start_y", "end_x", "end_y"}),
    "wait_for_state": frozenset({"state"}),
    "wait_for_state_change": frozenset({"from_state", "to_state"}),
    "wait_for_value": frozenset({"expected"}),
    "verify_value": frozenset({"expected"}),
    "verify_state": frozenset({"state"}),
    "scroll_until": frozenset({"locator"}),
}
_BATCH_ELEMENT_WAIT_ACTIONS = frozenset(
    {
        "wait_for_hidden",
        "wait_for_enabled",
        "wait_for_state",
        "wait_for_state_change",
        "wait_for_value",
    }
)
# Keys each step may carry; anything else (usually a typo) fails validation.
_EL_KEYS = frozenset({"ref", "locator", "parent_ref"})
# Element-action steps also take "timeout": how long to wait for the target.
_ACT_KEYS = _EL_KEYS | {"timeout"}
# Actions that need an enabled target (get_value / scroll_into_view do not).
_ENABLED_ACTIONS = frozenset(
    {"click_element", "set_value", "toggle", "select", "expand", "collapse"}
)
_OBSERVE_FORMATS = frozenset({"json", "outline"})
_WAIT_KEYS = frozenset({"timeout", "interval"})
_XY_KEYS = frozenset({"x", "y"})
_STEP_KEYS: dict[str, frozenset[str]] = {
    **{a: _ACT_KEYS for a in _BATCH_ELEMENT_ACTIONS},
    "set_value": _ACT_KEYS | {"value"},
    "type_text": frozenset({"text"}),
    "keypress": frozenset({"key"}),
    "hotkey": frozenset({"keys"}),
    "click": _XY_KEYS | {"button", "method"},
    "double_click": _XY_KEYS | {"method"},
    "right_click": _XY_KEYS | {"method"},
    "scroll": _XY_KEYS | {"dx", "dy", "method"},
    "drag": frozenset({"start_x", "start_y", "end_x", "end_y", "button", "method"}),
    "wait_for_element": _WAIT_KEYS
    | {"role", "name", "automation_id", "locator", "parent_ref"}
    | {"max_depth", "max_elements", "include_offscreen"},
    "wait_for_hidden": _EL_KEYS | _WAIT_KEYS,
    "wait_for_enabled": _EL_KEYS | _WAIT_KEYS,
    "wait_for_state": _EL_KEYS | _WAIT_KEYS | {"state"},
    "wait_for_state_change": _EL_KEYS | _WAIT_KEYS | {"from_state", "to_state"},
    "wait_for_value": _EL_KEYS | _WAIT_KEYS | {"expected"},
    "wait_for_stable": _WAIT_KEYS | {"settle"},
    "wait_for_active": _WAIT_KEYS,
    "screenshot": frozenset({"max_width", "image_format", "quality"}),
    "observe": frozenset(
        {"format", "interactive_only", "max_depth", "max_elements", "include_offscreen"}
    ),
    "verify_value": _EL_KEYS | {"expected"},
    "verify_state": _EL_KEYS | {"state"},
    "verify_visible": _EL_KEYS,
    "verify_focus": _EL_KEYS,
    "scroll_until": frozenset(
        {"locator", "container", "dx", "dy", "max_scrolls", "settle", "timeout", "method"}
        | {"max_depth", "max_elements"}
    ),
}
_VALID_VERIFY_TYPES = frozenset({"value", "state", "visible", "focus"})
_LOCATOR_KEYS = frozenset({"role", "name", "automation_id"})
_VALID_ON_ERROR = frozenset({"stop", "continue", "abort"})
# "activate" (default): bring the window forward if needed; "require": fail
# instead of stealing focus; "ignore": no foreground check.
FOCUS_POLICIES = ("activate", "require", "ignore")


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    """A finite real number: inf/nan would disable the deadlines built from it."""
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def _is_str(v: Any) -> bool:
    return isinstance(v, str)


def _is_word(v: Any) -> bool:
    return isinstance(v, str) and bool(v)


# Value checks per step key, run before any step executes.
_STEP_VALUE_CHECKS: dict[str, tuple[Callable[[Any], bool], str]] = {
    **{
        k: (_is_int, "an integer")
        for k in ("x", "y", "dx", "dy", "start_x", "start_y", "end_x", "end_y")
    },
    "keys": (
        lambda v: isinstance(v, list) and bool(v) and all(_is_word(k) for k in v),
        "a non-empty list of key names",
    ),
    "key": (_is_word, "a non-empty string"),
    "text": (_is_str, "a string"),
    "value": (_is_str, "a string"),
    "expected": (_is_str, "a string"),
    **{k: (_is_word, "a non-empty string") for k in ("state", "from_state", "to_state")},
    # null = not given, as the executor treats these.
    **{
        k: (lambda v: v is None or _is_str(v), "a string")
        for k in ("ref", "parent_ref", "role", "name", "automation_id")
    },
    **{k: (lambda v: _is_num(v) and v >= 0, "a finite number >= 0") for k in ("timeout", "settle")},
    "interval": (lambda v: _is_num(v) and v > 0, "a finite number > 0"),
    "max_depth": (lambda v: _is_int(v) and v >= 0, "an integer >= 0"),
    "max_elements": (lambda v: _is_int(v) and v >= 1, "an integer >= 1"),
    "max_scrolls": (lambda v: _is_int(v) and 1 <= v <= 200, "an integer from 1 to 200"),
    "container": (_is_word, "a non-empty string"),
    "max_width": (lambda v: _is_int(v) and v >= 0, "an integer >= 0"),
    "quality": (lambda v: _is_int(v) and 1 <= v <= 100, "an integer from 1 to 100"),
    "image_format": (
        lambda v: isinstance(v, str) and v.lower() in ("png", "jpeg", "jpg"),
        "one of ['jpeg', 'jpg', 'png']",
    ),
    "button": (lambda v: v in ("left", "right", "middle"), "one of ['left', 'middle', 'right']"),
    "method": (lambda v: v in MOUSE_METHODS, f"one of {list(MOUSE_METHODS)}"),
    "format": (
        lambda v: isinstance(v, str) and v in _OBSERVE_FORMATS,
        f"one of {sorted(_OBSERVE_FORMATS)}",
    ),
    **{
        k: (lambda v: isinstance(v, bool), "true or false")
        for k in ("optional", "include_offscreen", "interactive_only")
    },
}
# Steps that produce exactly one element, so their ref can be captured via
# 'as' and referenced by later steps as "$name".
_AS_CAPABLE_ACTIONS = _BATCH_ELEMENT_ACTIONS | {"wait_for_element", "scroll_until"}
# Batch wait steps report their condition outcome under these keys; a False
# value means the condition was NOT met within the timeout, which must mark
# the step failed instead of returning a silently "successful" wait.
_WAIT_RESULT_KEYS = (
    "hidden",
    "enabled",
    "has_state",
    "transitioned",
    "value_matches",
    "stable",
    "active",
)


def _locator_errors(i: int, label: str, locator: Any) -> list[str]:
    """Errors for a step's 'locator' or a guard's 'exists'."""
    if not isinstance(locator, dict):
        return [
            f"step {i}: {label} must be an object with role/name/automation_id, "
            f"got {type(locator).__name__}"
        ]
    errors = [
        f"step {i}: unknown locator key {key!r}; allowed: {sorted(_LOCATOR_KEYS)}"
        for key in sorted(set(locator) - _LOCATOR_KEYS)
    ]
    if not any(locator.get(k) for k in _LOCATOR_KEYS):
        errors.append(f"step {i}: {label} needs at least one of {sorted(_LOCATOR_KEYS)}")
    return errors


def _capture_ref_errors(i: int, key: str, val: str, seen_as: set[str]) -> list[str]:
    if not _CAPTURE_REF.fullmatch(val):
        return [f"step {i}: {key}={val!r} is not a valid $name capture reference"]
    if val[1:] not in seen_as:
        return [f"step {i}: {key}={val!r} refers to no earlier step's 'as': {val[1:]!r}"]
    return []


def _when_errors(i: int, when: Any, seen_as: set[str]) -> list[str]:
    """Errors for a 'when' guard."""
    if isinstance(when, str):
        if not when.startswith("$"):
            return [f"step {i}: when must be '$name' or {{'exists': locator}}, got {when!r}"]
        return _capture_ref_errors(i, "when", when, seen_as)
    if not isinstance(when, dict):
        return [f"step {i}: when must be '$name' or {{'exists': locator}}, got {when!r}"]
    errors = [
        f"step {i}: unknown 'when' key {key!r}; allowed: {sorted(_WHEN_KEYS)}"
        for key in sorted(set(when) - _WHEN_KEYS)
    ]
    if "exists" not in when:
        errors.append(f"step {i}: when needs 'exists' (a locator)")
    else:
        exists = when["exists"]
        errors.extend(_locator_errors(i, "when.exists", exists))
        if isinstance(exists, dict):
            for key in sorted(_LOCATOR_KEYS & set(exists)):
                check = _STEP_VALUE_CHECKS[key]
                if not check[0](exists[key]):
                    errors.append(f"step {i}: when.exists.{key} must be {check[1]}")
    timeout = when.get("timeout", WHEN_DEFAULT_TIMEOUT)
    if not _is_num(timeout) or timeout < 0:
        errors.append(f"step {i}: when.timeout must be a finite number >= 0, got {timeout!r}")
    return errors


def validate_steps(steps: list[dict]) -> list[str]:
    """Pre-validate all steps before executing any. Returns list of error strings."""
    errors: list[str] = []
    seen_as: set[str] = set()
    if not isinstance(steps, list):
        return ["steps must be a list"]
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            errors.append(f"step {i}: must be a dict, got {type(step).__name__}")
            continue
        action = step.get("action", "")
        if not action:
            errors.append(f"step {i}: missing 'action'")
            continue
        if not isinstance(action, str) or action not in _BATCH_ALL_ACTIONS:
            errors.append(
                f"step {i}: unknown action {action!r}. Supported: {sorted(_BATCH_ALL_ACTIONS)}"
            )
            continue
        # "as" and "verify" get their own, more specific errors below.
        allowed = _STEP_KEYS[action] | {"action", "id", "as", "verify", "optional", "when"}
        if "verify" in step:
            allowed = allowed | {"expected"}
        for key in sorted(set(step) - allowed):
            close = difflib.get_close_matches(key, allowed, n=1)
            hint = f" (did you mean {close[0]!r}?)" if close else ""
            errors.append(
                f"step {i}: unknown key {key!r} for {action!r}{hint}; allowed: {sorted(allowed)}"
            )
        required = _BATCH_REQUIRED.get(action, frozenset())
        for key in required:
            if key not in step:
                errors.append(f"step {i}: action {action!r} requires {key!r}")
        needs_ref = (
            action in _BATCH_ELEMENT_ACTIONS
            or action in _BATCH_ELEMENT_WAIT_ACTIONS
            or action in _BATCH_VERIFY_ACTIONS
        )
        # None = not given; "" is always an error.
        ref = step.get("ref")
        if needs_ref and isinstance(ref, str) and not ref:
            errors.append(f"step {i}: 'ref' must be a non-empty string, got {ref!r}")
        elif needs_ref and ref is None and "locator" not in step:
            errors.append(f"step {i}: action {action!r} requires 'ref' or 'locator'")
        parent_ref = step.get("parent_ref")
        if isinstance(parent_ref, str) and not parent_ref:
            errors.append(f"step {i}: 'parent_ref' must be a non-empty string, got {parent_ref!r}")
        # A ref names one element; a locator or parent_ref next to it would be ignored.
        if step.get("ref"):
            for key in ("locator", "parent_ref"):
                if step.get(key):
                    errors.append(
                        f"step {i}: give either 'ref' or {key!r}, not both "
                        f"({key!r} would be ignored)"
                    )
        locator = step.get("locator")
        if "locator" in step:
            errors.extend(_locator_errors(i, "'locator'", locator))
        if action == "wait_for_element" and not (
            any(step.get(k) for k in _LOCATOR_KEYS)
            or (isinstance(locator, dict) and any(locator.get(k) for k in _LOCATOR_KEYS))
        ):
            errors.append(
                f"step {i}: action {action!r} requires a 'locator' or role/name/automation_id"
            )
        verify = step.get("verify")
        if (
            action == "scroll_until"
            and step.get("dx", 0) == 0
            and step.get("dy", 0 if "dx" in step else _SCROLL_UNTIL_DEFAULTS["dy"]) == 0
        ):
            errors.append(f"step {i}: scroll_until needs a non-zero 'dx' or 'dy'")
        if verify is not None and action not in _AS_CAPABLE_ACTIONS:
            errors.append(
                f"step {i}: 'verify' is not supported for action {action!r} "
                f"(supported: {sorted(_AS_CAPABLE_ACTIONS)}); add a verify_* step instead"
            )
        if verify is not None and (
            not isinstance(verify, str) or verify not in _VALID_VERIFY_TYPES
        ):
            errors.append(
                f"step {i}: verify must be one of {sorted(_VALID_VERIFY_TYPES)}, got {verify!r}"
            )
        if verify is not None and verify in ("value", "state") and "expected" not in step:
            errors.append(f"step {i}: verify={verify!r} requires 'expected'")
        if verify is not None and verify == "focus" and action != "click_element":
            errors.append(
                f"step {i}: verify='focus' is only supported for click_element, got {action!r}"
            )
        values = dict(step)
        if isinstance(locator, dict):
            values.update({k: v for k, v in locator.items() if k in _LOCATOR_KEYS})
        for key, val in values.items():
            check = _STEP_VALUE_CHECKS.get(key)
            if check is not None and not check[0](val):
                errors.append(f"step {i}: {key} must be {check[1]}, got {val!r}")
        # Before this step's own 'as' is registered: a step cannot reference itself.
        for key in _CAPTURE_KEYS:
            val = step.get(key)
            if not (isinstance(val, str) and val.startswith("$")):
                continue
            errors.extend(_capture_ref_errors(i, key, val, seen_as))
        if "when" in step:
            errors.extend(_when_errors(i, step["when"], seen_as))
        as_name = step.get("as")
        if as_name is not None:
            if not isinstance(as_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", as_name):
                errors.append(f"step {i}: 'as' must be a valid identifier, got {as_name!r}")
            elif as_name in seen_as:
                errors.append(f"step {i}: 'as' name {as_name!r} already used by an earlier step")
            else:
                seen_as.add(as_name)
            if action not in _AS_CAPABLE_ACTIONS:
                errors.append(
                    f"step {i}: 'as' is not supported for action {action!r} "
                    f"(supported: {sorted(_AS_CAPABLE_ACTIONS)})"
                )
    return errors


# Returned with validation errors: nothing ran, so a corrected batch is safe to send.
VALIDATION_RECOVERY_HINT = "no steps ran: fix validation_errors and resend the batch."


# Error codes raised before an action reaches the app (lookup, focus and
# argument checks, waits); other errors may come from the action itself.
_NOT_DISPATCHED_CODES = frozenset(
    {
        "stale_ref",
        "ambiguous",
        "search_cap",
        "not_found",
        "unknown_window",
        "disabled",
        "not_foreground",
        "invalid_argument",
        "timeout",
    }
)


def _uncertain(result: dict) -> bool:
    """A step that did not succeed but may still have changed the UI."""
    return bool(result.get("has_side_effects")) and result["status"] != "success"


def needs_recovery_hint(results: list[dict], status: str) -> bool:
    """A hint is due when the batch did not succeed or a step's effect is uncertain."""
    return status != "success" or any(_uncertain(r) for r in results)


def _step_desc(result: dict) -> str:
    if result.get("id") is not None:
        return f"step {result['step']} (id={result['id']!r})"
    return f"step {result['step']}"


def _recovery_hint(results: list[dict], status: str) -> str:
    """What ran, what did not, and what must not be replayed."""
    failed_steps = [r for r in results if r["status"] in ("failed", "verification_failed")]
    first = failed_steps[0] if failed_steps else None
    uncertain = [r for r in results if _uncertain(r)]
    completed_effects = [
        r for r in results if r.get("has_side_effects") and r["status"] == "success"
    ]
    skipped_steps = [
        r for r in results if r["status"] == "skipped" and r.get("reason") not in _GUARD_SKIPS
    ]

    if status == "aborted":
        timed_out = any(r.get("reason") == "batch_timeout" for r in results)
        parts: list[str] = [
            "batch_timeout exceeded, so the remaining steps were not run"
            if timed_out
            else "batch was aborted"
        ]
    elif status == "failed":
        parts = ["batch failed"]
    else:
        # A successful batch whose optional step may still have changed the UI
        # (needs_recovery_hint asks for no other success hint).
        parts = ["batch succeeded, but a step's outcome is unknown"]

    if first is not None:
        desc = _step_desc(first)
        code = first.get("error_code") or "error"
        if first["status"] == "verification_failed" and first["action"] in _BATCH_VERIFY_ACTIONS:
            why = f" ({first['error_code']})" if first.get("error_code") else ""
            parts.append(f"{desc} check failed{why}; checks change nothing")
        elif first["status"] == "verification_failed":
            parts.append(
                f"{desc} failed verification: the action ran but the expected state"
                " was not reached, so do not re-run it before observing"
            )
        elif code == "outcome_unknown":
            parts.append(
                f"{desc} failed (outcome_unknown): it may have taken effect,"
                " so observe before retrying it"
            )
        elif first.get("has_side_effects"):
            parts.append(
                f"{desc} failed ({code}), but its action may already have taken effect,"
                " so observe before retrying it"
            )
        elif first.get("when", {}).get("met") is None and "when" in first:
            parts.append(
                f"{desc} failed ({code}) evaluating its 'when' guard, before its action was sent"
            )
        elif first.get("scrolls"):
            parts.append(
                f"{desc} failed ({code}) after scrolling {first['scrolls']} time(s):"
                " the view has moved, so observe before resuming"
            )
        elif code in _NOT_DISPATCHED_CODES:
            parts.append(f"{desc} failed ({code}) before its action was sent")
        else:
            parts.append(f"{desc} failed ({code})")

    # Reported separately from the first failure: such a step may be later in
    # the batch, and resuming from the first failure would replay it.
    others = [r for r in uncertain if r is not first]
    if others:
        steps = ", ".join(str(r["step"]) for r in others)
        parts.append(f"step(s) {steps} may have taken effect: observe before retrying")

    if completed_effects:
        parts.append(
            f"{len(completed_effects)} step(s) with side effects completed and cannot be undone"
        )
    if completed_effects or uncertain:
        parts.append(
            "re-observe the current state before resuming, and do NOT blindly replay"
            " steps with has_side_effects (send/submit/delete/purchase)"
        )

    if skipped_steps:
        parts.append(f"{len(skipped_steps)} step(s) were not run (skipped)")

    return "; ".join(parts) + "."


def validate_options(
    on_error: str,
    step_timeout: float,
    batch_timeout: float,
    auto_wait: float,
    focus_policy: str | None,
    *,
    auto_verify: bool = False,
    verify_focus: bool = True,
    capture_reuse: bool = True,
) -> None:
    """Raise ValueError for an invalid batch-level option (checked before the steps)."""
    if not isinstance(on_error, str) or on_error not in _VALID_ON_ERROR:
        raise ValueError(f"on_error must be one of {sorted(_VALID_ON_ERROR)}, got {on_error!r}")
    for name, val in (
        ("auto_verify", auto_verify),
        ("verify_focus", verify_focus),
        ("capture_reuse", capture_reuse),
    ):
        if not isinstance(val, bool):
            raise ValueError(f"{name} must be true or false, got {val!r}")
    # _is_num first: nan compares False to everything and would pass "<= 0".
    if not _is_num(step_timeout) or step_timeout <= 0:
        raise ValueError(f"step_timeout must be a finite number > 0, got {step_timeout}")
    if not _is_num(batch_timeout) or batch_timeout <= 0:
        raise ValueError(f"batch_timeout must be a finite number > 0, got {batch_timeout}")
    if not _is_num(auto_wait) or auto_wait < 0:
        raise ValueError(f"auto_wait must be a finite number >= 0, got {auto_wait}")
    if focus_policy is not None and focus_policy not in FOCUS_POLICIES:
        raise ValueError(
            f"focus_policy must be one of {list(FOCUS_POLICIES)}, got {focus_policy!r}"
        )


def run_batch(
    window: Window,
    steps: list[dict],
    *,
    on_error: str = "stop",
    auto_verify: bool = False,
    verify_focus: bool = True,
    focus_policy: str | None = None,
    capture_reuse: bool = True,
    step_timeout: float = 10.0,
    batch_timeout: float = 60.0,
    auto_wait: float = 5.0,
) -> dict:
    """Execute multiple actions in one call.

    Each step is a dict with keys:
      - ``action``: one of the supported batch actions (see below)
      - ``ref``: element ref (for element actions/waits/verifies); may
        be ``"$name"`` to reference an element captured by an earlier
        step's ``as`` (dynamic refs for UI created mid-batch)
      - ``locator``: optional dict with role/name/automation_id to
        resolve an element at execution time instead of using a ref
      - ``id``: optional step identifier echoed in results
      - ``verify``: optional — verify_value/verify_state/verify_visible/
        verify_focus after the action and include the result in the
        output. ``verify: "focus"`` (click_element only) checks that
        keyboard focus landed on the clicked element or a descendant —
        the cheap guard against typing into the wrong field.
      - ``as``: optional name (element actions, wait_for_element and
        scroll_until only) — capture the produced element's ref so later
        steps can reference it as ``"$name"``
      - ``when``: optional guard — ``{"exists": locator, "timeout": s}``
        (poll up to ``s``, default 0.5) or ``"$name"`` (that capture
        exists). If unmet, the step is ``skipped`` with ``reason``
        ``condition_not_met``. A step whose ``ref``/``parent_ref``/
        ``container`` names a capture whose step was skipped or
        ``optional_failed`` is skipped with ``capture_unavailable``.

    Batch-level parameters:
      - ``auto_verify``: when True, element actions without an explicit
        ``verify`` run the same deterministic readback verification as
        the ``act`` tool (set_value readback, toggle state change, ...)
        and the step becomes ``verification_failed`` on mismatch.
      - ``verify_focus``: when True (default), input actions (type_text,
        keypress, hotkey, clicks, ...) fail unless this window is the
        foreground window — SendInput events go to whatever has focus,
        and a wrong-focus batch silently types into the wrong app.
      - ``focus_policy``: how input steps treat the foreground check;
        overrides ``verify_focus`` when given. ``"activate"`` (what
        ``verify_focus=True`` means) activates the window once if needed,
        ``"require"`` fails instead of stealing focus, ``"ignore"`` (what
        ``verify_focus=False`` means) skips the check.
      - ``capture_reuse``: when True (default), element re-location
        within the batch reuses one captured tree instead of re-walking
        the whole UIA tree per step. Safe: provider actions still
        re-locate the live control by identity+RuntimeId, so a stale
        cache fails loudly rather than acting on a gone element. When a
        ref cannot be matched against the cache (element created
        mid-batch), the resolver automatically retries with a fresh
        capture. Per-step ``fresh_capture`` is implied by ``$name`` refs.

    Supported action categories:

    **Element actions** (require ``ref`` or ``locator``):
    click_element, set_value (``value``), get_value, toggle, select,
    expand, collapse, scroll_into_view

    **Input actions** (desktop-level, no ref):
    type_text (``text``), keypress (``key``), hotkey (``keys`` list),
    click (``x``, ``y``), double_click (``x``, ``y``),
    right_click (``x``, ``y``), scroll (``x``, ``y``, ``dx``, ``dy``),
    drag (``start_x``, ``start_y``, ``end_x``, ``end_y``)

    **Wait actions**:
    wait_for_element (``locator`` or role/name/automation_id, ``timeout``),
    wait_for_hidden (``ref``, ``timeout``),
    wait_for_enabled (``ref``, ``timeout``),
    wait_for_state (``ref``, ``state``, ``timeout``),
    wait_for_state_change (``ref``, ``from_state``, ``to_state``, ``timeout``),
    wait_for_value (``ref``, ``expected``, ``timeout``),
    wait_for_stable (``timeout``, ``settle``),
    wait_for_active (``timeout``)

    **Observe actions**:
    screenshot (optional ``max_width``, ``image_format``
    "png"|"jpeg", ``quality`` — returns image data plus ``mime_type``,
    ``scale`` and ``rect`` in the result),
    observe (returns elements)

    **Verify actions**:
    verify_value (``ref``, ``expected``),
    verify_state (``ref``, ``state``),
    verify_visible (``ref``),
    verify_focus (``ref``: keyboard focus is on it or a descendant)

    **Search actions**:
    scroll_until (``locator``; optional ``container`` ref, ``dx``, ``dy``
    (default -3, down; 0 when only ``dx`` is given), ``max_scrolls`` (20), ``settle`` (0.2s),
    ``timeout`` (10s)) — scrolls until the locator matches; returns
    ``element`` and ``scrolls``, ``end_reached`` when the list stopped moving

    ``on_error`` controls what happens when a step fails:
    - ``stop`` (default): stop executing; overall status ``failed``
    - ``continue``: continue executing remaining steps
    - ``abort``: stop executing; overall status ``aborted``

    Every step in ``steps`` gets a result: steps not run are ``skipped`` with
    ``reason`` ``previous_step_failed``, ``batch_timeout``,
    ``condition_not_met`` or ``capture_unavailable``.

    ``step_timeout`` (default 10s) and ``batch_timeout`` (default 60s)
    bound worst-case execution time. Both are soft: waits are cut to the
    time left, but a running action is never interrupted. An action that
    succeeds past ``step_timeout`` stays ``success`` with a ``warning``;
    once ``batch_timeout`` elapses, remaining steps are skipped.

    Returns a dict with:
    - ``status``: overall status (success, failed, aborted)
    - ``total_steps``: number of steps in the input
    - ``completed_steps``: steps that were executed (including failures)
    - ``failed_steps``: count of failed steps
    - ``results``: per-step result dicts
    - ``recovery_hint``: present when status is not ``success`` (including
      validation failures), or when a step that did not succeed may still
      have changed the UI; names the first failure, the steps whose effect
      is uncertain, how many side-effecting steps completed, and warns not
      to blindly replay non-idempotent actions

    Each result dict has:
    - ``step``: index, ``id``: step id if provided, ``action``: action name
    - ``status``: success, failed, verification_failed, skipped
    - ``action_ok``: whether the action itself succeeded
    - ``has_side_effects``: True when a mutating action (click, type,
      set_value, ...) was dispatched, raised ``outcome_unknown``, or was raw
      input that failed after sending began; the step may have changed UI
      state even if it or the batch failed
    - ``verification``: ``{"performed": bool, "passed": bool}`` if verify
      was requested or auto_verify produced a check
    - ``delivered_to``: for input actions, the window that has focus
    - ``captured``: the ``as`` name, when the step captured a ref
    - ``error``: error message if failed
    - ``elapsed_ms``: wall time spent on the step, in milliseconds
    - ``value``: for get_value
    - ``image``: base64 PNG for screenshot
    - ``elements``: for observe

    Wait steps (``wait_for_*``) are marked ``failed`` — and counted in
    ``failed_steps`` — when their condition is not met within the timeout
    (e.g. ``active: false``), instead of reporting a "successful" wait
    that detected nothing.
    """
    run = _BatchRun(window)
    validate_options(
        on_error,
        step_timeout,
        batch_timeout,
        auto_wait,
        focus_policy,
        auto_verify=auto_verify,
        verify_focus=verify_focus,
        capture_reuse=capture_reuse,
    )
    if focus_policy is None:
        focus_policy = "activate" if verify_focus else "ignore"
    errors = validate_steps(steps)
    if errors:
        return {
            "status": "failed",
            "total_steps": len(steps),
            "completed_steps": 0,
            "failed_steps": 0,
            "results": [],
            "validation_errors": errors,
            "recovery_hint": VALIDATION_RECOVERY_HINT,
        }

    ctx: dict = {
        "captured": {},
        "pinned": [],
        "auto_verify": auto_verify,
        "focus_policy": focus_policy,
        "capture_reuse": capture_reuse,
        "cache": {"elements": None, "snapshot": None, "truncated": False},
        "capture_budget": None,
        "auto_wait": auto_wait,
    }

    def capture_fn(fresh: bool = False) -> list[Element]:
        if fresh or not capture_reuse or ctx["cache"]["elements"] is None:
            budget = ctx.get("capture_budget") or {}
            cap = window._provider.capture_tree(
                window.window_id,
                max_depth=budget.get("max_depth", 8),
                max_elements=budget.get("max_elements", 500),
            )
            ctx["cache"]["elements"] = cap.elements
            ctx["cache"]["truncated"] = cap.truncated
            # A new capture invalidates the snapshot built from the old
            # one: its refs point at elements that are no longer the
            # objects the cache holds.
            ctx["cache"]["snapshot"] = None
        return ctx["cache"]["elements"]

    def snapshot_fn():
        """Snapshot of the current capture, reused until the cache refreshes.

        Locator steps need a snapshot to assign refs, but registering a
        new snapshot per step would churn the ref index and evict the
        snapshots the batch pinned. One snapshot per capture generation
        keeps locator steps as cheap as ref steps.
        """
        snap = ctx["cache"]["snapshot"]
        if snap is None:
            snap = window._state.new_snapshot(window.window_id, capture_fn())
            ctx["cache"]["snapshot"] = snap
        return snap

    ctx["capture_fn"] = capture_fn
    ctx["snapshot_fn"] = snapshot_fn

    def pin_ref(ref) -> None:
        if not ref or (isinstance(ref, str) and ref.startswith("$")):
            return
        sid = window._state.snapshot_id_of(ref)
        if sid and sid not in ctx["pinned"]:
            window._state.pin(sid)
            ctx["pinned"].append(sid)

    try:
        for step in steps:
            if isinstance(step, dict):
                for key in _CAPTURE_KEYS:
                    pin_ref(step.get(key))

        results: list[dict] = []
        failed = 0
        aborted = False
        skip_reason: str | None = None
        batch_deadline = time.monotonic() + batch_timeout
        # 'as' names that produced no element (skipped or optional_failed).
        absent: dict[str, int] = {}
        for i, step in enumerate(steps):
            window._desktop.check_cancelled()
            if skip_reason:
                results.append(
                    {
                        "step": i,
                        "id": step.get("id"),
                        "action": step.get("action", ""),
                        "status": "skipped",
                        "reason": skip_reason,
                        "has_side_effects": False,
                    }
                )
                continue

            if time.monotonic() >= batch_deadline:
                results.append(
                    {
                        "step": i,
                        "id": step.get("id"),
                        "action": step.get("action", ""),
                        "status": "skipped",
                        "reason": "batch_timeout",
                        "error": f"batch_timeout ({batch_timeout}s) exceeded",
                        "has_side_effects": False,
                    }
                )
                aborted = True
                skip_reason = "batch_timeout"
                continue

            ctx["batch_deadline"] = batch_deadline
            guard: dict | None = None
            skip = run._dependency_skip(step, absent)
            if skip is None:
                try:
                    guard = run._check_when(step, ctx)
                except OperationCancelled:
                    raise
                except Exception as exc:
                    guard = {"met": False, "error": exc}
                if guard is not None and guard["met"] is False and "error" not in guard:
                    skip = {"reason": "condition_not_met", "when": guard}
            if skip is not None:
                if step.get("as"):
                    absent[step["as"]] = i
                results.append(
                    {
                        "step": i,
                        "id": step.get("id"),
                        "action": step.get("action", ""),
                        "status": "skipped",
                        **skip,
                        "has_side_effects": False,
                    }
                )
                continue

            step, sub_error = run._substitute_captures(step, ctx["captured"])
            if guard is not None and "error" in guard:
                # The guard could not be evaluated.
                exc = guard.pop("error")
                result = {
                    "step": i,
                    "id": step.get("id"),
                    "action": step.get("action", ""),
                    "status": "failed",
                    "action_ok": False,
                    "has_side_effects": False,
                    "error": f"when: {exc}",
                    "error_code": error_code(exc),
                    "when": {"met": None, "detail": "the guard could not be evaluated"},
                }
            elif sub_error:
                result = {
                    "step": i,
                    "id": step.get("id") if isinstance(step, dict) else None,
                    "action": step.get("action", "") if isinstance(step, dict) else "",
                    "status": "failed",
                    "action_ok": False,
                    "has_side_effects": False,
                    "error": sub_error,
                    "error_code": "invalid_argument",
                }
                if guard is not None:
                    result["when"] = guard
            else:
                step_start = time.monotonic()
                ctx["step_deadline"] = step_start + step_timeout
                result = run._execute_batch_step(i, step, ctx)
                if guard is not None:
                    result["when"] = guard
                activate_elapsed = ctx.pop("activate_elapsed", 0.0)
                if (
                    result["status"] == "success"
                    and step.get("action", "") not in _BATCH_BOUNDED_ACTIONS
                    and time.monotonic() - step_start - activate_elapsed > step_timeout
                ):
                    # The action already happened; failing it would stop the batch wrongly.
                    result["warning"] = f"step took longer than step_timeout ({step_timeout}s)"
            if (
                isinstance(step, dict)
                and step.get("optional")
                and result["status"] in ("failed", "verification_failed")
            ):
                result["status"] = "optional_failed"
            as_name = step.get("as") if isinstance(step, dict) else None
            if as_name and result["status"] != "success":
                # Captured before a failed check: later steps must not use it.
                ctx["captured"].pop(as_name, None)
                result.pop("captured", None)
                if result["status"] == "optional_failed":
                    absent[as_name] = i  # dependents are skipped, not failed
            results.append(result)
            if result["status"] not in ("success", "optional_failed"):
                failed += 1
                if on_error != "continue":
                    skip_reason = "previous_step_failed"
                    aborted = on_error == "abort"

        completed = len(results)
        skipped = sum(1 for r in results if r["status"] == "skipped")
        if aborted:
            status = "aborted"
        elif failed > 0:
            status = "failed"
        else:
            status = "success"
        batch_result = {
            "status": status,
            "total_steps": len(steps),
            "completed_steps": completed - skipped,
            "failed_steps": failed,
            "results": results,
        }
        if needs_recovery_hint(results, status):
            batch_result["recovery_hint"] = _recovery_hint(results, status)
        return batch_result
    finally:
        for sid in ctx["pinned"]:
            window._state.unpin(sid)


# Bound as Window.batch: errors and help() keep naming the public method.
run_batch.__name__, run_batch.__qualname__ = "batch", "Window.batch"


class _BatchRun:
    """Per-call helpers for ``run_batch``; ``w`` is the window being driven."""

    def __init__(self, window: Window) -> None:
        self.w = window

    def _substitute_captures(self, step: dict, captured: dict[str, str]) -> tuple[dict, str | None]:
        """Replace ``"$name"`` refs with refs captured by earlier ``as`` steps.

        Returns the (possibly copied) step and an error message when the
        reference is unknown. Never mutates the caller's step dict.
        """
        if not isinstance(step, dict):
            return step, None
        out = step
        for key in _CAPTURE_KEYS:
            val = step.get(key)
            if isinstance(val, str) and val.startswith("$"):
                ref = captured.get(val[1:])
                if ref is None:
                    return step, (
                        f"unknown capture {val!r}: no earlier step declared 'as': {val[1:]!r}"
                    )
                if out is step:
                    out = dict(step)
                out[key] = ref
        return out, None

    @staticmethod
    def _dependency_skip(step: dict, absent: dict[str, int]) -> dict | None:
        """Skip info when *step* uses a ``$name`` that produced no element."""
        for key in _CAPTURE_KEYS:
            val = step.get(key)
            if isinstance(val, str) and val.startswith("$") and val[1:] in absent:
                return {
                    "reason": "capture_unavailable",
                    "detail": f"{key}={val!r}: step {absent[val[1:]]} produced no element "
                    "(skipped or optional_failed)",
                }
        return None

    def _check_when(self, step: dict, ctx: dict) -> dict | None:
        """Evaluate the step's ``when`` guard (None if it has none); registers nothing.

        Unmet means absent: a search that kept failing or hit its cap raises.
        """
        when = step.get("when")
        if when is None:
            return None
        if isinstance(when, str):
            if when[1:] in ctx["captured"]:
                return {"met": True}
            return {"met": False, "detail": f"{when} was not captured"}
        loc = when["exists"]
        role, name, aid = loc.get("role"), loc.get("name"), loc.get("automation_id")
        timeout = when.get("timeout", WHEN_DEFAULT_TIMEOUT)
        deadline = ctx.get("batch_deadline")
        if deadline is not None:
            timeout = max(0.0, min(timeout, deadline - time.monotonic()))
        started = time.monotonic()
        limit = started + timeout
        while True:
            last_error: ProviderError | None = None
            capped = False
            try:
                _raw, pool, capped = self.w._search_capped(
                    role, name, aid, None, DEEP_MAX_DEPTH, DEEP_MAX_ELEMENTS, True
                )
                met = bool(Locator(pool).find(role=role, name=name, automation_id=aid))
            except (WindowNotFoundError, SearchCapError):
                raise  # retrying can't help
            except ProviderError as exc:  # maybe transient: retry
                last_error, met = exc, False
            if met or time.monotonic() >= limit:
                break
            self.w._desktop._pause(0.1)
        info: dict[str, Any] = {
            "met": met,
            "waited_ms": round((time.monotonic() - started) * 1000, 1),
        }
        if not met:
            if last_error is not None:
                raise last_error
            if capped:
                raise SearchCapError(
                    f"search for {loc} hit its cap ({DEEP_MAX_ELEMENTS} elements): "
                    "absence not proven, so the guard cannot decide"
                )
            info["detail"] = f"no element matched {loc} within {round(timeout, 3)}s"
        return info

    def _resolve_batch_ref(self, step: dict, action: str, ctx: dict | None = None) -> ElementHandle:
        """Resolve a ref or locator to an ElementHandle for batch steps.

        Locator steps resolve against the batch capture (not a private
        ``find`` walk) so they share the capture cache and the escalated
        budget with ref steps; otherwise a deep element reachable only at
        the find-level budget would fail for locator steps while succeeding
        for ref steps.
        """
        ref = step.get("ref")
        if ref:
            el = self.w._state.get_element(ref)
            capture = ctx["capture_fn"] if ctx else None
            return ElementHandle(self.w, el, capture=capture)
        locator = step.get("locator")
        if locator or action == "wait_for_element":
            loc = locator or step
            capture = ctx["capture_fn"] if ctx else None

            parent_ref = step.get("parent_ref")

            def find_one(snap) -> Element:
                pool = snap.elements
                if parent_ref:
                    pool = self.w._children_of(pool, parent_ref)
                return Locator(pool).find_one(
                    role=loc.get("role"),
                    name=loc.get("name"),
                    automation_id=loc.get("automation_id"),
                )

            if parent_ref:
                found = self.w._scoped_children(parent_ref, DEEP_MAX_ELEMENTS, False)
            else:
                found = self.w._fast_find(
                    role=loc.get("role"),
                    name=loc.get("name"),
                    automation_id=loc.get("automation_id"),
                )
            if found is not None:
                el = Locator(found).find_one(
                    role=loc.get("role"),
                    name=loc.get("name"),
                    automation_id=loc.get("automation_id"),
                )
                sid = ctx.get("fast_snapshot") if ctx else None
                if sid and sid in self.w._state._snapshots:
                    self.w._state.extend_snapshot(sid, [el])
                else:
                    sid = self.w._state.new_snapshot(self.w.window_id, [el]).snapshot_id
                    if ctx:
                        ctx["fast_snapshot"] = sid
                        self.w._state.pin(sid)
                        ctx["pinned"].append(sid)
                return ElementHandle(self.w, el, capture=capture)
            if not ctx:
                return ElementHandle(
                    self.w,
                    find_one(self.w._state.new_snapshot(self.w.window_id, self.w._capture())),
                )
            try:
                return ElementHandle(self.w, find_one(ctx["snapshot_fn"]()), capture=capture)
            except LookupError as exc:
                if str(exc).startswith("Ambiguous"):
                    raise
            # Missing from the cache: the UI may have changed (a dialog opened),
            # so re-walk at the current budget; go deep only if that walk was cut off.
            ctx["capture_fn"](fresh=True)
            try:
                return ElementHandle(self.w, find_one(ctx["snapshot_fn"]()), capture=capture)
            except LookupError as exc:
                if str(exc).startswith("Ambiguous") or not self._escalate(ctx):
                    raise
            return ElementHandle(self.w, find_one(ctx["snapshot_fn"]()), capture=capture)
        raise ProviderError(f"Action {action!r} requires 'ref' or 'locator'")

    def _warm_ref(self, handle: ElementHandle, ctx: dict) -> Element:
        """Resolve the ref once up front so capture-cache misses retry fresh.

        With capture reuse, a ref captured mid-batch (``as``) is not in the
        cached tree yet; resolving it against the cache would raise
        StaleRefError even though the element is live. Retrying after a
        fresh capture fixes the mapping. Resolution only — the provider
        still re-locates the live control at act time, so this can never
        cause double-clicking: an exception here fails the step before any
        action runs.

        If the fresh capture (default 8/500 budget) still cannot find the
        element and that walk was truncated, escalates to find-level budget (20/3000) before declaring
        the ref stale. This handles deep web/Electron trees where the
        element exists but is beyond the default capture depth. The
        escalated budget is written back into the batch cache so subsequent
        steps benefit from the deeper capture without re-walking.

        Only used with ``capture_reuse``: the escalation needs a pre-flight
        resolve, which costs an extra capture. With ``capture_reuse=False``
        every action already walks the tree fresh at the default budget, so
        a pre-flight would double the walks for no benefit.
        """
        try:
            return handle._resolved()
        except (ProviderError, StaleRefError):
            if self.w._desktop._fast.get("read"):
                raise  # the provider read the live control; a re-walk can't help
            try:
                return handle._resolved(fresh=True)
            except (ProviderError, StaleRefError):
                if not self._escalate(ctx):
                    raise
                return handle._resolved()

    def _actionable(
        self, step: dict, action: str, ctx: dict, result: dict
    ) -> tuple[ElementHandle, Element | None]:
        """Resolve an element step's target, waiting until it exists and is enabled.

        Waits up to the step's ``timeout`` (default: the batch ``auto_wait``),
        never past the step or batch deadline. Offscreen targets are scrolled into view.
        Returns the handle and the element it resolved to (for the action to
        reuse), or None when only the snapshot record was checked.
        """
        started = time.monotonic()
        limit = started + step.get("timeout", ctx.get("auto_wait", 0.0))
        for deadline in (ctx.get("step_deadline"), ctx.get("batch_deadline")):
            if deadline is not None:
                limit = min(limit, deadline)
        attempt = 0
        while True:
            try:
                if (
                    attempt
                    and step.get("locator")
                    and self.w._desktop._fast.get("find") is not True
                ):
                    ctx["capture_fn"](fresh=True)
                handle = self._resolve_batch_ref(step, action, ctx)
                if attempt:
                    live = resolved = handle._resolved(fresh=True)
                elif ctx.get("capture_reuse"):
                    live = resolved = self._warm_ref(handle, ctx)
                else:
                    # A cheap provider read when available; never an extra tree walk.
                    resolved = self.w._read(handle.element.ref)
                    live = resolved or handle.element
            except LookupError as exc:
                if str(exc).startswith("Ambiguous") or time.monotonic() >= limit:
                    raise
            else:
                if action not in _ENABLED_ACTIONS or live.enabled:
                    break
                if time.monotonic() >= limit:
                    raise ElementDisabledError(f"{live.role}/{live.name!r} is disabled")
            attempt += 1
            self.w._desktop._pause(0.1)
        if attempt:
            result["waited_ms"] = round((time.monotonic() - started) * 1000, 1)
        self.w._scroll_if_offscreen(handle, live, action, result)
        return handle, resolved

    def _escalate(self, ctx: dict) -> bool:
        """Re-walk at the deep budget if the last walk was truncated; False if pointless."""
        if not ctx["cache"]["truncated"] or ctx.get("capture_budget") == _DEEP_BUDGET:
            return False
        ctx["capture_budget"] = dict(_DEEP_BUDGET)
        ctx["capture_fn"](fresh=True)
        return True

    def _ensure_input_target(self, result: dict, ctx: dict) -> None:
        """Apply the batch focus policy before raw input; records ``delivered_to``."""
        desktop = self.w._desktop
        if ctx["focus_policy"] != "ignore":

            def on_target(win: Window | None) -> bool:
                return desktop.receives_input_for(self.w.window_id, win and win.window_id)

            active = desktop.get_active_window()
            if not on_target(active) and ctx["focus_policy"] == "require":
                raise NotForegroundError(
                    "input would be delivered to "
                    f"{active.title if active else 'no active window'!r}, "
                    f"not this window ({self.w.title!r}); focus_policy='require' "
                    "does not activate it"
                )
            if not on_target(active):
                activate_start = time.monotonic()
                act_result = self.w.activate()
                ctx["activate_elapsed"] = time.monotonic() - activate_start
                active = desktop.get_active_window()
                if not on_target(active):
                    raise NotForegroundError(
                        "input would be delivered to "
                        f"{active.title if active else 'no active window'!r}, "
                        f"not this window ({self.w.title!r}); auto-activate "
                        f"failed (attempts={act_result['attempts']}, "
                        f"foreground={act_result.get('foreground')}); "
                        "set focus_policy='ignore' to bypass"
                    )
                result["auto_activated"] = True
        result["delivered_to"] = desktop.focus_snapshot()

    def _scroll_until(self, step: dict, result: dict, ctx: dict) -> None:
        """Wheel-scroll ``container`` (default: the window) until ``locator`` matches.

        Stops at ``max_scrolls``, the deadlines, or the list end (two scrolls
        with pixels and tree unchanged). View-only: no side effects.
        """
        opts = {**_SCROLL_UNTIL_DEFAULTS, **step}
        if "dx" in step and "dy" not in step:
            opts["dy"] = 0  # horizontal only
        loc = step["locator"]
        role, name, aid = loc.get("role"), loc.get("name"), loc.get("automation_id")
        desktop = self.w._desktop
        started = time.monotonic()
        limit = started + opts["timeout"]
        for deadline in (ctx.get("step_deadline"), ctx.get("batch_deadline")):
            if deadline is not None:
                limit = min(limit, deadline)
        depth = step.get("max_depth", DEEP_MAX_DEPTH)
        budget = step.get("max_elements", DEEP_MAX_ELEMENTS)

        capped = False

        def probe() -> Element | None:
            nonlocal capped
            raw, pool, capped = self.w._search_capped(role, name, aid, None, depth, budget, True)
            els = Locator(pool).find(role=role, name=name, automation_id=aid)
            if len(els) > 1:
                raise LookupError(
                    f"Ambiguous locator: {len(els)} elements match "
                    f"role={role!r} name={name!r} automation_id={aid!r}"
                )
            if els:
                self.w._state.new_snapshot(self.w.window_id, raw)
                return els[0]
            return None

        def area():
            container = step.get("container")
            if container:
                live = ElementHandle(self.w, self.w._state.get_element(container))._resolved()
                rect = live.rect
            else:
                live, rect = None, self.w.info().rect
            if rect.width <= 0 or rect.height <= 0:
                raise ProviderError(f"scroll area has no size: {rect}")
            return live, rect

        def fingerprint(rect) -> bytes:
            return desktop.screenshot(rect, max_width=160).png_bytes

        def tree_signature(container: Element | None) -> tuple | None:
            """The container's rows (else the window tree); None if unreadable."""
            provider = self.w._provider
            try:
                if container is not None:
                    with contextlib.suppress(NotImplementedError):
                        kids = provider.get_children(container, limit=DEEP_MAX_ELEMENTS)
                        return tuple((k.identity, k.rect, k.offscreen) for k in kids)
                cap = provider.capture_tree(self.w.window_id, max_depth=8, max_elements=500)
            except WindowNotFoundError:
                raise
            except ProviderError:
                return None
            return tuple((e.identity, e.rect) for e in cap.elements)

        scrolls = unchanged = 0
        rect = last = last_tree = container_el = None

        def give_up(exc: ProviderError) -> ProviderError:
            result["scrolls"] = scrolls
            if capped:  # absence not proven
                return SearchCapError(
                    f"{exc}; the last search hit its cap, so the element may exist: "
                    "narrow the locator or raise max_elements"
                )
            return exc

        found = probe()
        while found is None:
            if scrolls >= opts["max_scrolls"]:
                raise give_up(
                    ElementNotFoundError(
                        f"{role}/{name!r} not found after max_scrolls={scrolls} scrolls"
                    )
                )
            if unchanged >= 2:
                result["end_reached"] = not capped
                raise give_up(
                    ElementNotFoundError(
                        f"{role}/{name!r} not found: reached the end after {scrolls} scrolls"
                    )
                )
            if time.monotonic() >= limit:
                allowed = round(limit - started, 3)
                raise give_up(
                    WaitTimeout(f"{role}/{name!r} not found within {allowed}s ({scrolls} scrolls)")
                )
            if rect is None:
                # Activation may move the window: read the rect after it.
                self._ensure_input_target(result, ctx)
                container_el, rect = area()
                last = fingerprint(rect)
                last_tree = tree_signature(container_el)
            center = rect.center
            desktop.scroll(
                center.x,
                center.y,
                dx=opts.get("dx", 0),
                dy=opts["dy"],
                method=opts.get("method", "input"),
            )
            scrolls += 1
            result["scrolls"] = scrolls  # kept if a later read fails
            # The cached tree shows the old rows.
            ctx["cache"]["elements"] = None
            ctx["cache"]["snapshot"] = None
            desktop._pause(opts["settle"])
            now = fingerprint(rect)
            if now == last:
                # Pixels may never change (no capture permission, covered
                # window), so the tree must agree from the second still frame.
                tree = tree_signature(container_el)
                if last_tree is None or tree is None or tree == last_tree:
                    unchanged += 1
                else:
                    unchanged = 0
                last_tree = tree
            else:
                unchanged, last_tree = 0, None
            last = now
            found = probe()
        result["scrolls"] = scrolls
        handle = ElementHandle(self.w, found, capture=ctx.get("capture_fn"))
        self.w._scroll_if_offscreen(handle, found, "scroll_until", result)
        result["_handle"] = handle
        result["element"] = handle.element.to_dict()

    def _execute_batch_step(self, i: int, step: dict, ctx: dict) -> dict:
        """Execute a single batch step and return its result dict."""
        action = step.get("action", "")
        step_id = step.get("id")
        started = time.monotonic()
        result: dict = {
            "step": i,
            "id": step_id,
            "action": action,
            "status": "failed",
            "action_ok": False,
            "has_side_effects": False,
        }
        try:
            self._run_batch_action(action, step, result, ctx)
            result["action_ok"] = True
            result["has_side_effects"] = action in _BATCH_SIDE_EFFECT_ACTIONS
            # A wait step whose condition timed out is a failure, not a
            # success: the booleans below are False exactly when the
            # condition was not met, and treating that as "success" hides
            # the very situation waits exist to detect.
            unmet = [k for k in _WAIT_RESULT_KEYS if result.get(k) is False]
            result["status"] = "success"
            as_name = step.get("as")
            if as_name is not None:
                handle = result.get("_handle")
                if handle is None:
                    result["status"] = "failed"
                    result["error"] = (
                        f"action {action!r} does not produce an element; 'as' cannot capture"
                    )
                else:
                    ref = handle.element.ref
                    ctx["captured"][as_name] = ref
                    result["captured"] = as_name
                    sid = self.w._state.snapshot_id_of(ref)
                    if sid and sid not in ctx["pinned"]:
                        self.w._state.pin(sid)
                        ctx["pinned"].append(sid)
            if result.pop("_auto_verify_failed", False) and result["status"] == "success":
                result["status"] = "verification_failed"
            if result.get("verified") is False:
                result["status"] = "verification_failed"
            verify = step.get("verify")
            if verify:
                handle = result.pop("_handle", None)
                if handle is None and action in _BATCH_ELEMENT_ACTIONS:
                    ref = step.get("ref")
                    if ref:
                        el = self.w._state.get_element(ref)
                        handle = ElementHandle(self.w, el)
                if handle is not None:
                    seen = self.w.check(handle, verify, step.get("expected"))
                    passed = seen["verified"]
                    result["verification"] = {"performed": True, "passed": passed}
                    for key in ("actual", "error_code"):
                        if key in seen:
                            result["verification"][key] = seen[key]
                    if not passed:
                        result["status"] = "verification_failed"
                else:
                    result["verification"] = {"performed": False, "passed": False}
                    result["verification_error"] = "no element handle available for verify"
            if unmet and result["status"] == "success":
                result["status"] = "failed"
                result["error"] = "wait condition not met within timeout: " + ", ".join(
                    f"{k}=false" for k in unmet
                )
                result["error_code"] = "timeout"
        except OperationCancelled:
            raise
        except Exception as exc:
            result["error"] = str(exc)
            result["error_code"] = error_code(exc)
            # outcome_unknown means the action was issued and may have taken
            # effect. Raw input is not classified that finely (a type_text can
            # fail on line 2 after line 1 and its Enter landed), so any failure
            # after sending began counts, except argument errors. This errs
            # toward caution: an unknown key name also fails here, unsent.
            maybe_delivered = result["error_code"] == "outcome_unknown" or (
                result.get("_input_sent") and result["error_code"] != "invalid_argument"
            )
            if maybe_delivered:
                result["has_side_effects"] = action in _BATCH_SIDE_EFFECT_ACTIONS
        result.pop("_handle", None)
        result.pop("_input_sent", None)
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
        return result

    def _run_batch_action(self, action: str, step: dict, result: dict, ctx: dict) -> None:
        """Dispatch a single batch action. May set keys on result."""
        if action == "scroll_until":
            self._scroll_until(step, result, ctx)
        elif action in _BATCH_ELEMENT_ACTIONS:
            handle, live = self._actionable(step, action, ctx, result)
            result["_handle"] = handle
            if result.get("auto_scrolled"):
                live = None  # the scroll moved it: the action reads its new position
            if action == "get_value":
                result["value"] = handle.get_value(resolved=live)
            elif ctx["auto_verify"] and step.get("verify") is None:
                payload = self.w.verified_element_action(
                    action, handle, value=step.get("value"), resolved=live
                )
                result["verification"] = payload["verification"]
                if not payload["ok"]:
                    result["_auto_verify_failed"] = True
            elif action == "click_element":
                handle.click(resolved=live)
            elif action == "set_value":
                handle.set_value(step["value"], resolved=live)
            elif action == "toggle":
                handle.toggle(resolved=live)
            elif action == "select":
                handle.select(resolved=live)
            elif action == "expand":
                handle.expand(resolved=live)
            elif action == "collapse":
                handle.collapse(resolved=live)
            elif action == "scroll_into_view":
                handle.scroll_into_view(resolved=live)
        elif action in _BATCH_INPUT_ACTIONS:
            desktop = self.w._desktop
            self._ensure_input_target(result, ctx)
            method = step.get("method", "input")
            # From here on input may reach the app: a later failure can leave
            # it partly delivered (a typed line and its Enter, a pressed key).
            result["_input_sent"] = True
            if action == "type_text":
                verification = desktop.type_text_with_readback(step["text"])
                result["verification"] = verification
                if verification["performed"] and not verification["passed"]:
                    result["_auto_verify_failed"] = True
            elif action == "keypress":
                desktop.press_key(step["key"])
            elif action == "hotkey":
                desktop.hotkey(*step["keys"])
            elif action == "click":
                desktop.click(
                    step["x"], step["y"], button=step.get("button", "left"), method=method
                )
            elif action == "double_click":
                desktop.double_click(step["x"], step["y"], method=method)
            elif action == "right_click":
                desktop.right_click(step["x"], step["y"], method=method)
            elif action == "scroll":
                desktop.scroll(
                    step["x"],
                    step["y"],
                    dx=step.get("dx", 0),
                    dy=step.get("dy", 0),
                    method=method,
                )
            elif action == "drag":
                desktop.drag(
                    Point(step["start_x"], step["start_y"]),
                    Point(step["end_x"], step["end_y"]),
                    button=step.get("button", "left"),
                    method=method,
                )
        elif action in _BATCH_WAIT_ACTIONS:
            timeout = step.get("timeout", 10.0)
            interval = step.get("interval", 0.25)
            # A wait step's own timeout must not outlive the step/batch
            # budget: otherwise a single wait_for_* with timeout=60 blows
            # through a 15s step_timeout and a 120s batch_timeout, and the
            # post-hoc check can only report the overrun after the fact.
            remaining = [
                limit - time.monotonic()
                for limit in (ctx.get("step_deadline"), ctx.get("batch_deadline"))
                if limit is not None
            ]
            if remaining:
                timeout = max(0.0, min(timeout, min(remaining)))
            if action == "wait_for_element":
                handle = self.w.wait_for_element(
                    role=step.get("role") or step.get("locator", {}).get("role"),
                    name=step.get("name") or step.get("locator", {}).get("name"),
                    automation_id=step.get("automation_id")
                    or step.get("locator", {}).get("automation_id"),
                    parent_ref=step.get("parent_ref"),
                    timeout=timeout,
                    interval=interval,
                    max_depth=step.get("max_depth", DEEP_MAX_DEPTH),
                    max_elements=step.get("max_elements", DEEP_MAX_ELEMENTS),
                    include_offscreen=step.get("include_offscreen", True),
                )
                result["_handle"] = handle
                result["element"] = handle.element.to_dict()
            elif action == "wait_for_hidden":
                handle = self._resolve_batch_ref(step, action, ctx)
                result["hidden"] = self.w.wait_for_hidden(
                    handle, timeout=timeout, interval=interval
                )
            elif action == "wait_for_enabled":
                handle = self._resolve_batch_ref(step, action, ctx)
                result["enabled"] = self.w.wait_for_enabled(
                    handle, timeout=timeout, interval=interval
                )
            elif action == "wait_for_state":
                handle = self._resolve_batch_ref(step, action, ctx)
                result["has_state"] = self.w.wait_for_state(
                    handle, step["state"], timeout=timeout, interval=interval
                )
            elif action == "wait_for_state_change":
                handle = self._resolve_batch_ref(step, action, ctx)
                result["transitioned"] = self.w.wait_for_state_change(
                    handle, step["from_state"], step["to_state"], timeout=timeout, interval=interval
                )
            elif action == "wait_for_value":
                handle = self._resolve_batch_ref(step, action, ctx)
                result["value_matches"] = self.w.wait_for_value(
                    handle, step["expected"], timeout=timeout, interval=interval
                )
            elif action == "wait_for_stable":
                settle = step.get("settle", 0.5)
                result["stable"] = self.w.wait_for_stable(
                    timeout=timeout, interval=interval, settle=settle
                )
            elif action == "wait_for_active":
                result["active"] = self.w.wait_for_active(timeout=timeout, interval=interval)
        elif action in _BATCH_OBSERVE_ACTIONS:
            if action == "screenshot":
                import base64

                shot = self.w.screenshot(
                    max_width=step.get("max_width", 0),
                    image_format=step.get("image_format", "png"),
                    quality=step.get("quality", 85),
                )
                result["image"] = base64.b64encode(shot.png_bytes).decode("ascii")
                result["mime_type"] = shot.mime_type
                result["scale"] = shot.scale
                result["rect"] = {
                    "left": shot.rect.left,
                    "top": shot.rect.top,
                    "width": shot.rect.width,
                    "height": shot.rect.height,
                }
            elif action == "observe":
                obs = self.w.observe(
                    max_depth=step.get("max_depth", 8),
                    max_elements=step.get("max_elements", 500),
                    include_offscreen=step.get("include_offscreen", False),
                    interactive_only=step.get("interactive_only", False),
                    format=step.get("format", "json"),
                )
                for key in ("elements", "outline", "snapshot_id", "truncated"):
                    if key in obs:
                        result[key] = obs[key]
        elif action in _BATCH_VERIFY_ACTIONS:
            handle = self._resolve_batch_ref(step, action, ctx)
            result["_handle"] = handle
            kind = action.removeprefix("verify_")
            expected = {"value": step.get("expected"), "state": step.get("state")}.get(kind)
            seen = self.w.check(handle, kind, expected)
            result["verified"] = seen["verified"]
            if "actual" in seen:
                result["actual"] = seen["actual"]
            if "error_code" in seen:  # the target could not be read (e.g. stale_ref)
                result["error_code"] = seen["error_code"]
