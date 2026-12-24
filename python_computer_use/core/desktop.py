from __future__ import annotations

import contextlib
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from python_computer_use.core.batch import _ENABLED_ACTIONS, run_batch, validate_steps
from python_computer_use.core.errors import error_code
from python_computer_use.core.handle import ElementHandle
from python_computer_use.core.locator import DEEP_MAX_DEPTH, DEEP_MAX_ELEMENTS, Locator
from python_computer_use.core.monitors import monitor_away_from, monitor_for, placement
from python_computer_use.core.outline import filter_interactive, render_outline
from python_computer_use.core.state import StateManager
from python_computer_use.core.types import (
    MOUSE_METHODS,
    Element,
    Monitor,
    Point,
    Rect,
    Screenshot,
    WindowInfo,
)
from python_computer_use.providers.base import (
    AmbiguousElementError,
    DesktopProvider,
    ElementDisabledError,
    ElementNotFoundError,
    OperationCancelled,
    ProviderError,
    SearchCapError,
    StaleRefError,
    WaitTimeout,
    WindowNotFoundError,
)


def _validate_wait_args(timeout: float, interval: float) -> None:
    if timeout < 0:
        raise ValueError(f"timeout must be >= 0, got {timeout}")
    if interval <= 0:
        raise ValueError(f"interval must be > 0, got {interval}")


# Longest value preview echoed in tool payloads (a focused textarea can hold
# kilobytes; the agents only needs enough to recognise the field).
_PREVIEW_CHARS = 160


def _preview_text(value: str | None) -> str | None:
    if value is None or len(value) <= _PREVIEW_CHARS:
        return value
    return f"{value[:_PREVIEW_CHARS]}… ({len(value)} chars)"


def _preview_control(control: dict[str, Any]) -> dict[str, Any]:
    out = dict(control)
    if isinstance(out.get("value"), str):
        out["value"] = _preview_text(out["value"])
    return out


def _mouse_method(method: str) -> str:
    if method not in MOUSE_METHODS:
        raise ValueError(f"method must be one of {list(MOUSE_METHODS)}, got {method!r}")
    return method


def _normalized(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


# A leading list marker: "- ", "* ", "+ ", "1. ", "2) " (up to 3 digits).
# The trailing \s+ requirement keeps "-5" and "1.5x" from matching.
LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+")
# A line holding nothing but a marker: what an editor inserts after Enter.
_BARE_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s*$")


def strip_auto_list_marker(line: str, current_line: str) -> str:
    """Drop *line*'s leading list marker when the editor already inserted one.

    Markdown editors (GitHub, GitLab, Notion) auto-continue lists: pressing
    Enter on a "- item" line inserts a fresh "- " before the cursor, so
    typing the next "- item" verbatim produces "- - item". When both the
    editor's current line is a bare marker and the line about to be typed
    starts with one, the editor's wins. A current line with content ("- old
    item") is existing text, not an auto-insert, so nothing is stripped.
    """
    if LIST_MARKER_RE.match(line) and _BARE_MARKER_RE.match(current_line):
        return LIST_MARKER_RE.sub("", line, count=1)
    return line


_ENTER_SETTLE_S, _ENTER_RETRIES = 0.05, 4


def settled_last_line(
    read: Callable[[], dict | None], previous: str, retries: int = _ENTER_RETRIES
) -> str | None:
    """The focused field's last line once it reflects the Enter just sent.

    UIA values lag: while the last line still equals *previous* (the line typed
    before Enter), re-read up to *retries* times. None when there is no value.
    """
    for attempt in range(retries + 1):
        focused = read()
        if not focused or "value" not in focused:
            return None
        last = _normalized(focused["value"]).split("\n")[-1]
        if last.rstrip() != previous.rstrip() or attempt == retries:
            return last
        time.sleep(_ENTER_SETTLE_S)
    return None


# UIA CurrentValue is refreshed cross-thread and can lag the last keystroke;
# a readback taken immediately may see the pre-typing value. Retry briefly
# when the only complaint is "unchanged" or "missing" — real failures
# (focus moved, control gone, mangled text) persist across retries.
_TYPE_READBACK_SETTLE_S = 0.15
_TYPE_READBACK_RETRIES = 3


def _type_readback_verification(
    text: str, before: dict[str, Any] | None, after: dict[str, Any] | None
) -> dict[str, Any]:
    """Compare the focused control's value before/after typing *text*.

    Shared by ``type_text`` verification: returns the same
    ``{performed, passed, detail, before, after}`` shape as the element
    action readbacks.
    """

    def _result(performed: bool, passed: bool, detail: str) -> dict[str, Any]:
        return {
            "performed": performed,
            "passed": passed,
            "detail": detail,
            "before": _preview_text((before or {}).get("value")),
            "after": _preview_text((after or {}).get("value")),
        }

    if before is None or "value" not in before:
        return _result(
            False,
            False,
            "focused control exposes no value pattern; typed text cannot be read back",
        )
    if after is None or "value" not in after:
        return _result(
            True,
            False,
            "the focused control (or its value pattern) disappeared during typing",
        )

    def _ident(control: dict[str, Any]) -> tuple[Any, Any, Any]:
        return (control.get("role"), control.get("name"), control.get("automation_id"))

    if _ident(after) != _ident(before):
        return _result(True, False, f"focus moved during typing, now on {_ident(after)!r}")
    after_value = after["value"]
    if after_value == before["value"]:
        return _result(True, False, "value unchanged after typing (the input had no effect)")
    after_norm = _normalized(after_value)
    before_norm = _normalized(before["value"])
    # A typed line must occur more often than before typing: text already in
    # the field doesn't count, and a replaced selection (even one sharing a
    # prefix with the new text) does.
    missing = [
        line
        for line in _normalized(text).split("\n")
        if line.strip() and after_norm.count(line) <= before_norm.count(line)
    ]
    if missing:
        return _result(True, False, f"typed text missing from the field: {missing[:3]!r}")
    return _result(True, True, f"readback contains the typed text ({len(after_value)} chars)")


# States that are meaningful for toggle-style elements (toggle can flip any
# of these; a tree-item toggle flips expanded/collapsed).
_TOGGLE_STATES = frozenset({"checked", "unchecked", "indeterminate", "pressed"})
_EXPAND_STATES = frozenset({"expanded", "collapsed"})
# The single state each element action must produce for its verification to
# pass (when the element exposes the relevant states at all).
_ACT_GOAL_STATES = {"select": "selected", "expand": "expanded", "collapse": "collapsed"}
_CLICK_FOCUS_SETTLE_S = 0.05


class Window:
    def __init__(self, desktop: Desktop, info: WindowInfo) -> None:
        self._desktop = desktop
        self._provider = desktop.provider
        self._state = desktop.state
        self._info = info

    @property
    def window_id(self) -> str:
        return self._info.window_id

    @property
    def title(self) -> str:
        return self._info.title

    def info(self) -> WindowInfo:
        return self._provider.get_window_info(self.window_id)

    def activate(
        self,
        *,
        timeout: float = 1.5,
        interval: float = 0.1,
        attempts: int = 3,
        stable_ms: int = 200,
        prefer_free_monitor: bool = True,
    ) -> dict:
        """Activate this window and verify the focus actually landed.

        ``SetForegroundWindow`` can silently fail (Windows foreground-lock
        rules, a modal dialog intercepting the call, another process stealing
        focus right back), so the provider call returning without error does
        NOT mean the window is focused. The returned dict reports whether the
        window really became the foreground window within *timeout*.

        Focus can also be stolen *right after* it lands (snap assist, a
        launcher, another app's timer). One success reading is therefore not
        proof: the window must stay foreground for *stable_ms* milliseconds,
        and the attempt is retried up to *attempts* times. On failure the
        result carries ``foreground`` — the window that actually has focus —
        so the caller can see who stole it instead of guessing.

        ``prefer_free_monitor`` moves the window off the monitor the terminal
        that drives this engine is on (multi-monitor hosts only; a maximized
        window stays maximized on the new screen) so the person watching can
        still see both the terminal and the automation. When a relocation was
        attempted the result carries ``monitor`` — ``{"moved", "monitor",
        "detail"?}`` — and the activation still proceeds even if the move
        failed.

        Returns ``{"window_id", "active", "attempts", "foreground"}`` where
        ``foreground`` is ``{"window_id", "title"}`` or None.
        """
        _validate_wait_args(timeout, interval)
        if attempts < 1:
            raise ValueError(f"attempts must be >= 1, got {attempts}")
        if stable_ms < 0:
            raise ValueError(f"stable_ms must be >= 0, got {stable_ms}")
        relocation = (
            self._desktop.move_to_free_monitor(self.window_id) if prefer_free_monitor else None
        )
        for attempt in range(1, attempts + 1):
            self._provider.activate_window(self.window_id)
            if self._wait_active_stable(timeout=timeout, interval=interval, stable_ms=stable_ms):
                result = {
                    "window_id": self.window_id,
                    "active": True,
                    "attempts": attempt,
                    "foreground": self._desktop.focus_snapshot(),
                }
                if relocation is not None:
                    result["monitor"] = relocation
                return result
        result = {
            "window_id": self.window_id,
            "active": False,
            "attempts": attempts,
            "foreground": self._desktop.focus_snapshot(),
        }
        if relocation is not None:
            result["monitor"] = relocation
        return result

    def _wait_active_stable(self, *, timeout: float, interval: float, stable_ms: int) -> bool:
        """True once this window is foreground and stays there for *stable_ms*."""
        if not self.wait_for_active(timeout=timeout, interval=interval):
            return False
        if stable_ms <= 0:
            return True
        deadline = time.monotonic() + stable_ms / 1000.0
        while time.monotonic() < deadline:
            self._desktop._pause(min(interval, max(0.01, deadline - time.monotonic())))
            try:
                if not self.info().is_active:
                    return False
            except ProviderError:
                return False
        return True

    def _capture(
        self,
        *,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> list[Element]:
        return self._provider.capture_tree(
            self.window_id,
            max_depth=max_depth,
            max_elements=max_elements,
            include_offscreen=include_offscreen,
        ).elements

    def _read(self, ref: str) -> Element | None:
        """Re-read *ref*'s element through the provider, without a tree walk.

        None when the provider has no ``read_element``; callers then walk.
        """
        original = self._state.get_element(ref)
        if original.window_id and original.window_id != self.window_id:
            raise StaleRefError(
                f"Ref {ref} belongs to window {original.window_id!r}, not {self.window_id!r}"
            )
        fast = self._desktop._fast
        if fast.get("read") is False:
            return None
        try:
            live = self._provider.read_element(original)
        except NotImplementedError:
            fast["read"] = False
            return None
        except (SearchCapError, AmbiguousElementError):
            raise
        except ElementNotFoundError as exc:
            raise StaleRefError(
                f"Ref {ref} ({original.role}/{original.name!r}) is stale: {exc}"
            ) from None
        fast["read"] = True
        if (
            original.runtime_id
            and live.runtime_id != original.runtime_id
            and self._state._had_duplicates(ref, original)
        ):
            # One of several identical controls vanished; the survivor is another one.
            raise StaleRefError(f"Ref {ref} ({original.role}/{original.name!r}) is stale")
        live.ref, live.parent_ref = original.ref, original.parent_ref
        return live

    def _value_of(self, live: Element) -> str:
        """Value of an element ``ElementHandle._resolved`` just returned.

        With ``read_element``, every resolve is a live provider read that
        already carries the value, so no second lookup is needed. Otherwise
        the element may come from a cached capture: ask the provider.
        """
        if self._desktop._fast.get("read") is True and live.value is not None:
            return live.value
        return self._provider.get_value(live)

    def _fast_find(
        self,
        *,
        role: str | None,
        name: str | None,
        automation_id: str | None,
        include_offscreen: bool = False,
        max_results: int = DEEP_MAX_ELEMENTS,
    ) -> list[Element] | None:
        """In-app search through the provider; None when it has no ``find_elements``."""
        fast = self._desktop._fast
        if fast.get("find") is False:
            return None
        try:
            els = self._provider.find_elements(
                self.window_id,
                role=role,
                name=name,
                automation_id=automation_id,
                include_offscreen=include_offscreen,
                max_results=max_results,
            )
        except NotImplementedError:
            fast["find"] = False
            return None
        fast["find"] = True
        return els

    def _resolve(self, ref: str) -> Element:
        """Resolve *ref*: provider read if available, else a walk at the default
        budget, then at the deep one if that walk was truncated.
        """
        live = self._read(ref)
        if live is not None:
            return live
        truncated = False
        # An offscreen ref must be looked for among offscreen elements too.
        offscreen = self._state.get_element(ref).offscreen

        def shallow() -> list[Element]:
            nonlocal truncated
            cap = self._provider.capture_tree(
                self.window_id, max_depth=8, max_elements=500, include_offscreen=offscreen
            )
            truncated = cap.truncated
            return cap.elements

        try:
            return self._state.resolve(ref, self.window_id, shallow)
        except StaleRefError:
            if not truncated:
                raise
        return self._state.resolve(
            ref,
            self.window_id,
            lambda: self._capture(
                max_depth=DEEP_MAX_DEPTH,
                max_elements=DEEP_MAX_ELEMENTS,
                include_offscreen=offscreen,
            ),
        )

    def observe(
        self,
        *,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
        interactive_only: bool = False,
        format: str = "json",
    ) -> dict:
        """Capture and register the tree; ``format="outline"`` returns compact text.

        ``interactive_only`` hides non-actionable elements; all stay registered.
        """
        if format not in ("json", "outline"):
            raise ValueError(f"format must be 'json' or 'outline', got {format!r}")
        cap = self._provider.capture_tree(
            self.window_id,
            max_depth=max_depth,
            max_elements=max_elements,
            include_offscreen=include_offscreen,
        )
        snap = self._state.new_snapshot(self.window_id, cap.elements)
        elements = [e.to_dict() for e in snap.elements]
        shown = filter_interactive(elements) if interactive_only else elements
        result: dict[str, Any] = {
            "window": self._info.title,
            "window_id": self.window_id,
            "snapshot_id": snap.snapshot_id,
            "element_count": len(shown),
            # True when the walk hit max_elements/max_depth before the tree
            # was exhausted — the agent must not treat this as the full UI.
            "truncated": cap.truncated,
        }
        if format == "outline":
            result["outline"] = render_outline(elements, interactive_only=interactive_only)
        else:
            result["elements"] = shown
        return result

    def find(
        self,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        parent_ref: str | None = None,
        enabled: bool | None = None,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> ElementHandle:
        """Find one element, walking at most *max_depth* levels / *max_elements* nodes.

        The budget is the same as ``observe``: a browser's tree is far larger
        than 500 nodes, so a field deep in a page is only reachable by
        raising it rather than by assuming the element does not exist.
        """
        raw, pool = self._search(
            role, name, automation_id, parent_ref, max_depth, max_elements, include_offscreen
        )
        self._state.new_snapshot(self.window_id, raw)
        el = Locator(pool).find_one(
            role=role, name=name, automation_id=automation_id, enabled=enabled
        )
        return ElementHandle(self, el)

    def _children_of(self, elements: list[Element], parent_ref: str) -> list[Element]:
        """Elements whose parent is the one behind *parent_ref*.

        The parent is matched via ``StateManager.match``; no reliable match, no children.
        """
        parents = self._state.match(parent_ref, self.window_id, elements)
        if len(parents) != 1:
            return []
        parent = parents[0]
        return [
            e
            for e in elements
            if e._parent is parent or (parent.ref and e.parent_ref == parent.ref)
        ]

    def _search(
        self,
        role: str | None,
        name: str | None,
        automation_id: str | None,
        parent_ref: str | None,
        max_depth: int,
        max_elements: int,
        include_offscreen: bool = False,
    ) -> tuple[list[Element], list[Element]]:
        return self._search_capped(
            role, name, automation_id, parent_ref, max_depth, max_elements, include_offscreen
        )[:2]

    def _search_capped(
        self,
        role: str | None,
        name: str | None,
        automation_id: str | None,
        parent_ref: str | None,
        max_depth: int,
        max_elements: int,
        include_offscreen: bool = False,
    ) -> tuple[list[Element], list[Element], bool]:
        """(elements to register, candidates, whether the search hit its cap).

        In-app search, or the parent's children for parent_ref, else a walk.
        """
        if parent_ref is None:
            els = self._fast_find(
                role=role,
                name=name,
                automation_id=automation_id,
                include_offscreen=include_offscreen,
                max_results=max_elements,
            )
            if els is not None:
                return els, els, len(els) >= max_elements
        else:
            kids = self._scoped_children(parent_ref, max_elements, include_offscreen)
            if kids is not None:
                return kids, kids, False
        cap = self._provider.capture_tree(
            self.window_id,
            max_depth=max_depth,
            max_elements=max_elements,
            include_offscreen=include_offscreen,
        )
        # Scope before registering: new_snapshot may evict the parent ref's snapshot.
        pool = cap.elements if parent_ref is None else self._children_of(cap.elements, parent_ref)
        return cap.elements, pool, cap.truncated

    def _scoped_children(
        self, parent_ref: str, limit: int, include_offscreen: bool
    ) -> list[Element] | None:
        """Children of *parent_ref* read via the provider; None means walk instead.

        Only when the live parent has the original RuntimeId, so no lookalike stands in.
        """
        original = self._state.get_element(parent_ref)
        fast = self._desktop._fast
        if not original.runtime_id or fast.get("children") is False:
            return None
        try:
            live = self._read(parent_ref)
            if live is None or live.runtime_id != original.runtime_id:
                return None
            kids = self._provider.get_children(original, limit=limit + 1)
        except NotImplementedError:
            fast["children"] = False
            return None
        except WindowNotFoundError:
            raise
        except (SearchCapError, AmbiguousElementError, ElementNotFoundError):
            return None
        if len(kids) > limit:
            return None  # more than the budget: the capped walk decides
        if not include_offscreen:
            kids = [k for k in kids if not k.offscreen and k.rect.width > 0 and k.rect.height > 0]
        return kids

    def find_all(
        self,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        parent_ref: str | None = None,
        enabled: bool | None = None,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> list[ElementHandle]:
        return self.find_matches(
            role=role,
            name=name,
            automation_id=automation_id,
            parent_ref=parent_ref,
            enabled=enabled,
            max_depth=max_depth,
            max_elements=max_elements,
            include_offscreen=include_offscreen,
        )["handles"]

    def find_matches(
        self,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        parent_ref: str | None = None,
        enabled: bool | None = None,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> dict[str, Any]:
        """``find_all`` plus ``snapshot_id`` and ``truncated`` (the search hit its cap)."""
        raw, pool, truncated = self._search_capped(
            role, name, automation_id, parent_ref, max_depth, max_elements, include_offscreen
        )
        snap = self._state.new_snapshot(self.window_id, raw)
        els = Locator(pool).find(role=role, name=name, automation_id=automation_id, enabled=enabled)
        return {
            "snapshot_id": snap.snapshot_id,
            "truncated": truncated,
            "handles": [ElementHandle(self, e) for e in els],
        }

    def await_actionable(self, handle: ElementHandle, action: str, timeout: float) -> tuple:
        """Wait until *handle* is enabled (if *action* needs it), then scroll it into view.

        Returns ``(live element, extras)``; extras may hold waited_ms / auto_scrolled.
        """
        started = time.monotonic()
        extras: dict[str, Any] = {}
        while True:
            live = handle._resolved()
            if action not in _ENABLED_ACTIONS or live.enabled:
                break
            if time.monotonic() - started >= timeout:
                raise ElementDisabledError(f"{live.role}/{live.name!r} is disabled")
            self._desktop._pause(0.1)
        if time.monotonic() - started >= 0.1:
            extras["waited_ms"] = round((time.monotonic() - started) * 1000, 1)
        self._scroll_if_offscreen(handle, live, action, extras)
        return live, extras

    @staticmethod
    def _scroll_if_offscreen(handle: ElementHandle, live: Element, action: str, out: dict) -> None:
        if live.offscreen and action not in ("scroll_into_view", "get_value"):
            with contextlib.suppress(ProviderError):
                handle.scroll_into_view(resolved=live)
                out["auto_scrolled"] = True

    def verified_element_action(
        self,
        action: str,
        handle: ElementHandle,
        value: str | None = None,
        *,
        wait: float = 0.0,
        resolved: Element | None = None,
    ) -> dict:
        """Perform an element action, then verify its effect deterministically.

        The UI tree is re-read after the action and compared against the
        pre-action state, so a silently swallowed provider call (event was
        delivered but the UI did not change) is reported as ``ok: false``
        instead of passing unnoticed.

        Per-action checks (all read back from the live UIA tree):
        - ``set_value``: value-pattern readback must equal *value*. Skipped
          (``performed: false``) when the element does not expose a value
          pattern, since there is nothing to read back.
        - ``toggle``: reported toggle/expand states must change.
        - ``select``: element must report "selected" afterwards.
        - ``expand`` / ``collapse``: element must report the target state.
        - ``scroll_into_view``: element must no longer be offscreen.
        - ``click_element``: for an editable target (value pattern), the
          provider's focus query must report focus on the element or a
          descendant — a click that fails to transfer focus is reported as
          a verification failure instead of passing silently. For other
          targets the element is only re-resolved and its presence reported.

        Returns ``{"ok", "action", "ref", "verification"}`` where
        ``verification`` is ``{"performed", "passed", "detail", "before",
        "after"}``. ``ok`` is False only when a performed verification
        failed; when no deterministic check exists, ``ok`` stays True and
        ``performed`` is False so callers know the result is unverified.

        ``wait`` > 0 first waits that long for the element to be enabled and
        scrolls it into view (see ``await_actionable``). ``resolved`` is the
        element the caller just resolved, already waited for and scrolled
        (batch steps): it becomes the pre-action state without another read.
        """
        extras: dict[str, Any] = {}
        if resolved is not None:
            before = resolved
        elif wait > 0:
            before, extras = self.await_actionable(handle, action, wait)
        else:
            before = handle._resolved()
            self._scroll_if_offscreen(handle, before, action, extras)
        # A scroll moved the target: let the action read its new position.
        target = None if extras.get("auto_scrolled") else before
        if action == "click_element":
            handle.click(resolved=target)
        elif action == "set_value":
            if value is None:
                raise ValueError("set_value requires value")
            handle.set_value(value, resolved=target)
        elif action == "toggle":
            handle.toggle(resolved=target)
        elif action == "select":
            handle.select(resolved=target)
        elif action == "expand":
            handle.expand(resolved=target)
        elif action == "collapse":
            handle.collapse(resolved=target)
        elif action == "scroll_into_view":
            handle.scroll_into_view(resolved=target)
        else:
            raise ValueError(f"Unknown element action: {action!r}")
        try:
            after = handle._resolved(fresh=True)
        except (ProviderError, StaleRefError):
            after = None
        verification = self._verify_element_effect(action, handle, before, after, value)
        return {
            "ok": not (verification["performed"] and not verification["passed"]),
            "action": action,
            "ref": handle.element.ref,
            "verification": verification,
            **extras,
        }

    def _verify_element_effect(
        self,
        action: str,
        handle: ElementHandle,
        before: Element,
        after: Element | None,
        value: str | None,
    ) -> dict:
        if after is None:
            return {
                "performed": False,
                "passed": False,
                "detail": (
                    "element no longer present after action (it may have been "
                    "removed or its container closed by the action itself)"
                ),
                "before": sorted(before.states),
                "after": None,
            }

        def _result(performed: bool, passed: bool, detail: str) -> dict:
            return {
                "performed": performed,
                "passed": passed,
                "detail": detail,
                "before": sorted(before.states),
                "after": sorted(after.states),
            }

        if action == "set_value":
            if "value" not in after.patterns:
                return _result(
                    False,
                    False,
                    "element has no value pattern; readback verification unavailable",
                )
            try:
                # `after` was just read fresh; with read_element it carries the value.
                actual = self._value_of(after)
            except (ProviderError, StaleRefError) as exc:
                return _result(True, False, f"readback failed: {exc}")
            return _result(
                True,
                actual == value,
                f"value readback {actual!r} vs requested {value!r}",
            )

        if action == "toggle":
            relevant = _TOGGLE_STATES | _EXPAND_STATES
            performed = bool(relevant & set(before.states) or relevant & set(after.states))
            if not performed:
                return _result(
                    False,
                    False,
                    "element reports no toggle/expand states; verification unavailable",
                )
            return _result(
                True,
                set(before.states) != set(after.states),
                "toggle states changed"
                if set(before.states) != set(after.states)
                else "toggle states unchanged after toggle",
            )

        goal = _ACT_GOAL_STATES.get(action)
        if goal is not None:
            performed = goal in before.states or goal in after.states
            if not performed:
                return _result(
                    False,
                    False,
                    f"element never reports {goal!r} state; verification unavailable",
                )
            return _result(
                True,
                goal in after.states,
                f"state {goal!r} {'set' if goal in after.states else 'NOT set after action'}",
            )

        if action == "scroll_into_view":
            return _result(
                True,
                not after.offscreen,
                "element is on screen" if not after.offscreen else "element is still offscreen",
            )

        if action == "click_element" and "value" in after.patterns:
            time.sleep(_CLICK_FOCUS_SETTLE_S)
            try:
                contains = self._provider.focus_contains(after)
            except NotImplementedError:
                contains = None
            if contains is None:
                return _result(
                    False,
                    False,
                    "focus check unavailable; click effect unverified — "
                    "confirm the target field has focus before typing",
                )
            if contains:
                return _result(True, True, "focus is on the clicked field")
            # The focused control is only needed to explain a failure.
            focused = self._provider.focused_control()
            where = (
                f"{focused.get('role')}/{focused.get('name')!r} "
                f"(aid={focused.get('automation_id')!r})"
                if focused
                else "no focused control"
            )
            return _result(
                True, False, f"focus did NOT move to the clicked field; it is on {where}"
            )

        return _result(
            False,
            False,
            "click effects cannot be verified by state readback; "
            "use observe/verify for the expected outcome",
        )

    def _handles(self, elements: list[Element]) -> list[ElementHandle]:
        """Register a batch of elements in ONE snapshot and bind handles.

        Elements returned by targeted provider queries (``get_children``) have
        no ref yet; registering them in a snapshot gives them one so the
        normal resolve-before-act lifecycle applies.

        One snapshot per batch rather than per element: the state manager
        keeps a bounded snapshot history, so a snapshot per child would
        evict useful history much faster.
        """
        if not elements:
            return []
        snap = self._state.new_snapshot(self.window_id, elements)
        return [ElementHandle(self, e) for e in snap.elements]

    def screenshot(
        self,
        *,
        max_width: int = 0,
        image_format: str = "png",
        quality: int = 85,
    ) -> Screenshot:
        """Capture this window's current on-screen rectangle.

        The rect is read live (the window may have moved or been resized
        since the Window object was created). Coordinates follow the
        virtual-desktop convention documented on ``DesktopProvider.screenshot``.
        ``max_width``/``image_format``/``quality`` are forwarded to the
        provider — see ``DesktopProvider.screenshot``.
        """
        return self._provider.screenshot(
            self.info().rect,
            max_width=max_width,
            image_format=image_format,
            quality=quality,
        )

    def wait_until(
        self,
        predicate,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        _validate_wait_args(timeout, interval)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate(self):
                return True
            self._desktop._pause(interval)
        return predicate(self)

    def wait_for_element(
        self,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        parent_ref: str | None = None,
        enabled: bool | None = None,
        timeout: float = 10.0,
        interval: float = 0.25,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = True,
    ) -> ElementHandle:
        """Poll until an element matching the locator appears.

        "Appears" means the element exists in the UI tree, whether or not
        it is currently scrolled into view: offscreen elements are matched
        by default (``include_offscreen=True``) so a wait does not burn its
        whole timeout on a below-the-fold control. The matched element's
        ``offscreen`` flag (exposed via ``element.to_dict()``) tells the
        caller whether it must scroll into view before acting. Pass
        ``include_offscreen=False`` to require on-screen visibility.

        Transient provider failures (UIA COM errors mid-poll) are treated as
        "not yet" and retried; only a deadline expiry raises WaitTimeout.
        The element is registered in ONE snapshot when found, not one per
        poll, so a long wait does not bloat the state manager.
        """
        _validate_wait_args(timeout, interval)
        deadline = time.monotonic() + timeout
        last_error: ProviderError | None = None
        while True:
            raw: list[Element] = []
            try:
                raw, pool = self._search(
                    role,
                    name,
                    automation_id,
                    parent_ref,
                    max_depth,
                    max_elements,
                    include_offscreen,
                )
                els = Locator(pool).find(
                    role=role,
                    name=name,
                    automation_id=automation_id,
                    enabled=enabled,
                )
            except WindowNotFoundError:
                raise  # the window is gone: no element will appear in it
            except StaleRefError:
                raise  # parent_ref will not come back: waiting cannot help
            except ProviderError as exc:
                last_error = exc
                els = []
            else:
                last_error = None
            if len(els) == 1:
                # Register the whole capture in ONE snapshot (same as find):
                # a snapshot holding only the match would break parent_ref
                # links and sibling lookups. new_snapshot assigns refs in
                # place, so the matched object carries its ref afterwards.
                match = els[0]
                self._state.new_snapshot(self.window_id, raw)
                return ElementHandle(self, match)
            if len(els) > 1:
                raise LookupError(
                    f"Ambiguous locator: {len(els)} elements match "
                    f"role={role!r} name={name!r} automation_id={automation_id!r}"
                )
            if time.monotonic() >= deadline:
                cause = f" (last error: {type(last_error).__name__}: {last_error})"
                raise WaitTimeout(
                    f"Element role={role!r} name={name!r} aid={automation_id!r} "
                    f"not found within {timeout}s" + (cause if last_error else "")
                ) from None
            self._desktop._pause(interval)

    def wait_for_hidden(
        self,
        element: ElementHandle,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        """Poll until the element disappears from the window (or goes offscreen).

        The inverse of wait_for_element: for "wait until the progress
        indicator is gone" style checks. Returns True when the element is
        no longer found; False on timeout.
        """
        _validate_wait_args(timeout, interval)

        def _check(w: Window) -> bool:
            # Track the ref itself: an identical sibling must not keep it "visible".
            try:
                return w._resolve(element.element.ref).offscreen
            except StaleRefError:
                return True
            except ProviderError:
                return False

        return self.wait_until(_check, timeout=timeout, interval=interval)

    def wait_for_enabled(
        self,
        element: ElementHandle,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        """Poll until the element becomes enabled (e.g. a Save button after input)."""
        _validate_wait_args(timeout, interval)

        def _check(w: Window) -> bool:
            try:
                resolved = w._resolve(element.element.ref)
                return resolved.enabled
            except (ProviderError, StaleRefError):
                return False

        return self.wait_until(_check, timeout=timeout, interval=interval)

    def wait_for_state_change(
        self,
        element: ElementHandle,
        from_state: str,
        to_state: str,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        """Poll until the element transitions from *from_state* to *to_state*.

        Unlike wait_for_state (which only checks for the target state), this
        first confirms the element is in *from_state*, so it cannot be
        satisfied by an element that was already in *to_state* before the
        action that should trigger the transition.
        """
        _validate_wait_args(timeout, interval)
        seen_from = False

        def _check(w: Window) -> bool:
            nonlocal seen_from
            try:
                resolved = w._resolve(element.element.ref)
            except (ProviderError, StaleRefError):
                return False
            if from_state in resolved.states:
                seen_from = True
            return seen_from and to_state in resolved.states

        return self.wait_until(_check, timeout=timeout, interval=interval)

    def wait_for_stable(
        self,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
        settle: float = 0.5,
    ) -> bool:
        """Poll until the window's UI stops changing for *settle* seconds.

        "Stable" means two captures *settle* apart agree on the set of
        (identity, enabled, offscreen) tuples — layout shifts that don't
        change element identity are ignored. Useful after a bulk action
        (open document, refresh) before asserting on the final state.
        """
        _validate_wait_args(timeout, interval)
        if settle <= 0:
            raise ValueError(f"settle must be > 0, got {settle}")

        def _fingerprint(w: Window) -> frozenset:
            return frozenset((e.identity, e.enabled, e.offscreen) for e in w._capture())

        deadline = time.monotonic() + timeout
        try:
            last: frozenset | None = _fingerprint(self)
        except ProviderError:
            last = None  # like the polls below: a transient error is "not yet"
        last_changed = time.monotonic()
        while time.monotonic() < deadline:
            self._desktop._pause(interval)
            now = time.monotonic()
            try:
                cur = _fingerprint(self)
            except ProviderError:
                continue
            if last is None or cur != last:
                last = cur
                last_changed = now
            elif now - last_changed >= settle:
                return True
        return False

    def wait_for_active(self, *, timeout: float = 10.0, interval: float = 0.25) -> bool:
        """Poll until this window becomes the foreground window."""
        _validate_wait_args(timeout, interval)

        def _check(w: Window) -> bool:
            try:
                return w.info().is_active
            except ProviderError:
                return False

        return self.wait_until(_check, timeout=timeout, interval=interval)

    def wait_for_value(
        self,
        element: ElementHandle,
        expected: str,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        """Poll until the element's value equals *expected*."""
        _validate_wait_args(timeout, interval)

        def _check(w: Window) -> bool:
            try:
                return element.get_value() == expected
            except (ProviderError, StaleRefError):
                return False

        return self.wait_until(_check, timeout=timeout, interval=interval)

    def wait_for_state(
        self,
        element: ElementHandle,
        state: str,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        """Poll until the element's states contain *state*."""
        _validate_wait_args(timeout, interval)

        def _check(w: Window) -> bool:
            try:
                resolved = w._resolve(element.element.ref)
                return state in resolved.states
            except (ProviderError, StaleRefError):
                return False

        return self.wait_until(_check, timeout=timeout, interval=interval)

    def verify_value(self, element: ElementHandle, expected: str) -> bool:
        """Check (once, no retry) that the element's value equals *expected*."""
        try:
            return element.get_value() == expected
        except (ProviderError, StaleRefError):
            return False

    def verify_state(self, element: ElementHandle, state: str) -> bool:
        """Check (once, no retry) that *state* is in the element's states."""
        try:
            resolved = self._resolve(element.element.ref)
            return state in resolved.states
        except (ProviderError, StaleRefError):
            return False

    def verify_visible(self, element: ElementHandle) -> bool:
        """Check (once, no retry) that the element is onscreen."""
        try:
            resolved = self._resolve(element.element.ref)
            return not resolved.offscreen
        except (ProviderError, StaleRefError):
            return False

    def check(self, element: ElementHandle, check: str, expected: str | None = None) -> dict:
        """One verify check that reports what it saw: ``{verified, actual?, error_code?}``.

        ``actual`` is included only on failure (value, states, offscreen, or
        the focused control); ``expected`` is the value or state for those checks.
        """
        if check in ("value", "state") and expected is None:
            raise ValueError(f"check {check!r} requires expected")
        try:
            live = element._resolved(fresh=True)
            if check == "value":
                actual: Any = self._value_of(live)
                ok = actual == expected
            elif check == "state":
                actual = sorted(live.states)
                ok = expected in live.states
            elif check == "visible":
                actual = {"offscreen": live.offscreen}
                ok = not live.offscreen
            elif check == "focus":
                try:
                    ok = self._provider.focus_contains(live) is True
                except NotImplementedError:
                    ok = False
                # The focused control is only reported on failure.
                focused = None if ok else self._provider.focused_control()
                actual = _preview_control(focused) if focused else None
            else:
                raise ValueError(f"unknown check {check!r}")
        except (ProviderError, StaleRefError) as exc:
            return {"verified": False, "actual": None, "error_code": error_code(exc)}
        if ok:
            return {"verified": True}
        if check == "value" and isinstance(actual, str):
            actual = _preview_text(actual)
        return {"verified": False, "actual": actual}

    def verify_focus(self, element: ElementHandle) -> bool:
        """Check (once, no retry) that keyboard focus is on the element or a descendant."""
        try:
            resolved = self._resolve(element.element.ref)
        except (ProviderError, StaleRefError):
            return False
        try:
            return self._provider.focus_contains(resolved) is True
        except NotImplementedError:
            return False

    # Batch execution lives in core/batch.py.
    batch = run_batch
    _validate_batch_steps = staticmethod(validate_steps)


class Desktop:
    def __init__(self, provider: DesktopProvider | None = None) -> None:
        if provider is None:
            from python_computer_use.providers import create_provider

            provider = create_provider()
        self._provider = provider
        self._state = StateManager()
        # Optional provider capabilities, learned on first use: None = untried.
        self._fast: dict[str, bool | None] = {"read": None, "find": None}
        # Set by a caller (the MCP server) to cancel the running call's waits.
        self.cancel_event: threading.Event | None = None

    def _pause(self, seconds: float) -> None:
        """Sleep for a poll interval; raise OperationCancelled if cancelled meanwhile."""
        event = self.cancel_event
        if event is None:
            time.sleep(seconds)
        elif event.wait(seconds):
            raise OperationCancelled("the call was cancelled")

    def check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise OperationCancelled("the call was cancelled")

    @property
    def provider(self) -> DesktopProvider:
        return self._provider

    @property
    def state(self) -> StateManager:
        return self._state

    def list_windows(self) -> list[Window]:
        return [Window(self, w) for w in self._provider.list_windows()]

    def get_active_window(self) -> Window | None:
        info = self._provider.get_active_window()
        return Window(self, info) if info else None

    def connect(self, title_substring: str) -> Window:
        for w in self.list_windows():
            if title_substring.lower() in w.title.lower():
                return w
        raise ElementNotFoundError(f"No window with title containing {title_substring!r}")

    def wait_for_window(
        self,
        title_substring: str,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> Window:
        """Poll until a window whose title contains *title_substring* appears.

        Raises WaitTimeout if it does not appear within *timeout*.
        """
        _validate_wait_args(timeout, interval)
        deadline = time.monotonic() + timeout
        while True:
            try:
                return self.connect(title_substring)
            except (ElementNotFoundError, ProviderError):
                if time.monotonic() >= deadline:
                    raise WaitTimeout(
                        f"No window with title containing {title_substring!r} within {timeout}s"
                    ) from None
                self._pause(interval)

    def wait_for_window_closed(
        self,
        window_id: str,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        """Poll until the window with *window_id* is gone (closed or hidden).

        Returns True when the window no longer exists, False on timeout.
        Only "not found" proves the window is gone; any other provider error
        (a busy app missing a read timeout) is unknown, so polling continues.
        """
        _validate_wait_args(timeout, interval)

        def _check() -> bool:
            try:
                self._provider.get_window_info(window_id)
                return False
            except ElementNotFoundError:  # includes WindowNotFoundError
                return True
            except ProviderError:
                return False

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _check():
                return True
            self._pause(interval)
        return _check()

    # --- Raw input / vision (desktop-level) --------------------------------

    def receives_input_for(self, window_id: str, active_id: str | None) -> bool:
        """True when *active_id* is *window_id* or a window it owns (e.g. its modal dialog).

        Input to an owned dialog is input to the app the caller targeted;
        any other foreground window is a focus steal.
        """
        current = active_id
        for _ in range(8):  # owner chains are short; the cap guards against cycles
            if current is None:
                return False
            if current == window_id:
                return True
            try:
                current = self._provider.owner_window_id(current)
            except ProviderError:
                return False
        return False

    def focus_snapshot(self) -> dict | None:
        """The window — and control — that would receive desktop input now.

        Deterministic foreground check for input actions: SendInput events go
        to whatever window currently has focus, which is frequently NOT the
        window the caller intends (log windows, launchers and IME popups
        steal focus). Returns ``{"window_id", "title"}`` or None, plus a
        ``"focused"`` entry describing the focused control (role/name/
        automation id and a truncated ``value`` when it has one) when the
        provider can report it — that is what tells an agent its text would
        land in the page's search box rather than the address bar.
        """
        info = self._provider.get_active_window()
        if info is None:
            return None
        snap: dict[str, Any] = {"window_id": info.window_id, "title": info.title}
        focused = self._provider.focused_control()
        if focused is not None:
            snap["focused"] = _preview_control(focused)
        return snap

    # --- Monitors ----------------------------------------------------------

    def list_monitors(self) -> list[Monitor]:
        """The physical monitors ([] when the provider cannot enumerate them).

        A provider failure (e.g. EnumDisplayMonitors failing) is swallowed:
        monitor placement is a convenience and callers must never see it break
        activation.
        """
        try:
            return self._provider.list_monitors()
        except (NotImplementedError, ProviderError):
            return []

    def terminal_rect(self) -> Rect | None:
        """Screen rect of the terminal/IDE hosting this process (None = unknown)."""
        try:
            window_id = self._provider.terminal_window_id()
        except (NotImplementedError, ProviderError):
            return None
        if not window_id:
            return None
        try:
            return self._provider.get_window_info(window_id).rect
        except ProviderError:
            return None

    def move_to_free_monitor(self, window_id: str) -> dict[str, Any] | None:
        """Move *window_id* off the monitor the terminal sits on.

        Multi-monitor convenience so the user can watch the automation work
        instead of the controlled window covering the terminal. Returns None
        when nothing has to change — a single monitor, no terminal window
        found, the provider cannot enumerate monitors or move windows, the
        window already lives on a monitor without the terminal, or it is on
        no monitor at all. The move keeps the window's restored size. Otherwise
        returns ``{"moved": bool, "monitor": {...}, "detail"?: str}``; the
        window's maximize state is preserved and the move is re-read and
        retried once before being reported as failed.
        """
        monitors = self.list_monitors()
        if len(monitors) < 2:
            return None
        try:
            current = self._provider.get_window_info(window_id).rect
        except ProviderError:
            return None
        try:
            restored = self._provider.restored_rect(window_id)
        except (NotImplementedError, ProviderError):
            restored = current
        # Minimized windows are parked off-screen: judge by the restored rect.
        where = current if monitor_for(current, monitors) is not None else restored
        if monitor_for(where, monitors) is None:
            return None
        target = monitor_away_from(monitors, avoid=self.terminal_rect(), current=where)
        if target is None:
            return None
        # Restored size: the live rect is 160x28 (minimized) or the monitor (maximized).
        desired = placement(restored, target)
        detail = "window did not land on the target monitor"
        for _ in range(2):
            try:
                self._provider.move_window(window_id, desired)
            except NotImplementedError:
                return None
            except ProviderError as exc:
                detail = f"{type(exc).__name__}: {exc}"
                break
            try:
                moved = self._provider.get_window_info(window_id).rect
            except ProviderError as exc:
                detail = f"the window could not be re-read after the move: {exc}"
                break
            if monitor_for(moved, monitors) is target:
                return {"moved": True, "monitor": target.to_dict()}
        return {"moved": False, "monitor": target.to_dict(), "detail": detail}

    def screenshot(
        self,
        region: Rect | None = None,
        *,
        max_width: int = 0,
        image_format: str = "png",
        quality: int = 85,
    ) -> Screenshot:
        return self._provider.screenshot(
            region,
            max_width=max_width,
            image_format=image_format,
            quality=quality,
        )

    def click(self, x: int, y: int, *, button: str = "left", method: str = "input") -> None:
        self._provider.click(x, y, button=button, method=_mouse_method(method))

    def double_click(self, x: int, y: int, *, method: str = "input") -> None:
        self._provider.double_click(x, y, method=_mouse_method(method))

    def right_click(self, x: int, y: int, *, method: str = "input") -> None:
        self._provider.right_click(x, y, method=_mouse_method(method))

    def hotkey(self, *keys: str) -> None:
        self._provider.hotkey(*keys)

    def drag(
        self, start: Point, end: Point, *, button: str = "left", method: str = "input"
    ) -> None:
        self._provider.drag(start, end, button=button, method=_mouse_method(method))

    def type_text(self, text: str) -> str:
        return self._provider.type_text(text)

    def type_text_with_readback(self, text: str) -> dict[str, Any]:
        """Type *text*, then verify it landed in the focused control.

        Typing is fire-and-forget: the provider reports success even when the
        keystrokes went to the wrong field or an input method dropped
        characters. When the focused control exposes a value pattern, its
        value is read before and after and compared with what was typed.
        Returns the same ``{performed, passed, detail, before, after}`` shape
        as the element-action readbacks; ``performed`` is False when there is
        no value to read back (nothing to verify against).

        The after-read is retried briefly: UIA CurrentValue lags the last
        keystroke, so an immediate read can see the pre-typing value and
        report a false failure.
        """
        before = self._provider.focused_control()
        typed = self._provider.type_text(text)
        after = self._provider.focused_control()
        result = _type_readback_verification(typed, before, after)
        if result["passed"] or not result["performed"]:
            return result
        detail = result["detail"]
        if "unchanged" not in detail and "missing" not in detail:
            return result
        for _ in range(_TYPE_READBACK_RETRIES):
            time.sleep(_TYPE_READBACK_SETTLE_S)
            after = self._provider.focused_control()
            result = _type_readback_verification(typed, before, after)
            if result["passed"] or not result["performed"]:
                return result
            detail = result["detail"]
            if "unchanged" not in detail and "missing" not in detail:
                return result
        return result

    def press_key(self, key: str) -> None:
        self._provider.press_key(key)

    def scroll(self, x: int, y: int, *, dx: int = 0, dy: int = 0, method: str = "input") -> None:
        self._provider.scroll(x, y, dx=dx, dy=dy, method=_mouse_method(method))
