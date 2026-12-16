from __future__ import annotations

import time

from python_computer_use.core.locator import Locator
from python_computer_use.core.state import StateManager
from python_computer_use.core.types import Element, Point, Rect, Screenshot, WindowInfo
from python_computer_use.providers.base import (
    DesktopProvider,
    ElementNotFoundError,
    ProviderError,
    StaleRefError,
    WaitTimeout,
)


def _validate_wait_args(timeout: float, interval: float) -> None:
    if timeout < 0:
        raise ValueError(f"timeout must be >= 0, got {timeout}")
    if interval <= 0:
        raise ValueError(f"interval must be > 0, got {interval}")


_BATCH_ELEMENT_ACTIONS = frozenset(
    {
        "click_element",
        "set_value",
        "get_value",
        "toggle",
        "select",
        "expand",
        "collapse",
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
_BATCH_VERIFY_ACTIONS = frozenset({"verify_value", "verify_state", "verify_visible"})
_BATCH_ALL_ACTIONS = (
    _BATCH_ELEMENT_ACTIONS
    | _BATCH_INPUT_ACTIONS
    | _BATCH_WAIT_ACTIONS
    | _BATCH_OBSERVE_ACTIONS
    | _BATCH_VERIFY_ACTIONS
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
_VALID_VERIFY_TYPES = frozenset({"value", "state", "visible"})
_VALID_ON_ERROR = frozenset({"stop", "continue", "abort"})


class ElementHandle:
    """A located element bound to a window. Actions re-resolve before acting."""

    def __init__(self, window: Window, element: Element) -> None:
        self._window = window
        self._element = element

    @property
    def element(self) -> Element:
        return self._element

    def _resolved(self) -> Element:
        return self._window._state.resolve(
            self._element.ref,
            self._window.window_id,
            lambda: self._window._capture(),
        )

    def click(self) -> None:
        self._window._provider.click_element(self._resolved())

    def set_value(self, value: str) -> None:
        self._window._provider.set_value(self._resolved(), value)

    def get_value(self) -> str:
        return self._window._provider.get_value(self._resolved())

    def toggle(self) -> None:
        self._window._provider.toggle(self._resolved())

    def select(self) -> None:
        self._window._provider.select(self._resolved())

    def expand(self) -> None:
        self._window._provider.expand(self._resolved())

    def collapse(self) -> None:
        self._window._provider.collapse(self._resolved())

    def children(self) -> list[ElementHandle]:
        """Direct children of this element, as handles bound to the same window.

        The returned handles carry fresh refs registered with the window's
        state manager, so they can be acted on immediately.
        """
        resolved = self._resolved()
        kids = self._window._provider.get_children(resolved)
        return self._window._handles(kids)

    def __repr__(self) -> str:
        e = self._element
        return f"ElementHandle({e.role}/{e.name!r} ref={e.ref})"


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

    def activate(self) -> None:
        self._provider.activate_window(self.window_id)

    def _capture(self) -> list[Element]:
        return self._provider.capture_tree(self.window_id).elements

    def observe(
        self,
        *,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> dict:
        cap = self._provider.capture_tree(
            self.window_id,
            max_depth=max_depth,
            max_elements=max_elements,
            include_offscreen=include_offscreen,
        )
        snap = self._state.new_snapshot(self.window_id, cap.elements)
        return {
            "window": self._info.title,
            "window_id": self.window_id,
            "snapshot_id": snap.snapshot_id,
            "element_count": len(snap.elements),
            # True when the walk hit max_elements/max_depth before the tree
            # was exhausted — the agent must not treat this as the full UI.
            "truncated": cap.truncated,
            "elements": [e.to_dict() for e in snap.elements],
        }

    def find(
        self,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        parent_ref: str | None = None,
        enabled: bool | None = None,
    ) -> ElementHandle:
        raw = self._capture()
        snap = self._state.new_snapshot(self.window_id, raw)
        el = Locator(snap.elements).find_one(
            role=role,
            name=name,
            automation_id=automation_id,
            parent_ref=parent_ref,
            enabled=enabled,
        )
        return ElementHandle(self, el)

    def find_all(
        self,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        parent_ref: str | None = None,
        enabled: bool | None = None,
    ) -> list[ElementHandle]:
        raw = self._capture()
        snap = self._state.new_snapshot(self.window_id, raw)
        els = Locator(snap.elements).find(
            role=role,
            name=name,
            automation_id=automation_id,
            parent_ref=parent_ref,
            enabled=enabled,
        )
        return [ElementHandle(self, e) for e in els]

    def click_ref(self, ref: str) -> None:
        el = self._state.get_element(ref)
        ElementHandle(self, el).click()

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

    def screenshot(self) -> Screenshot:
        """Capture this window's current on-screen rectangle.

        The rect is read live (the window may have moved or been resized
        since the Window object was created). Coordinates follow the
        virtual-desktop convention documented on ``DesktopProvider.screenshot``.
        """
        return self._provider.screenshot(self.info().rect)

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
            time.sleep(interval)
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
    ) -> ElementHandle:
        """Poll until an element matching the locator appears.

        Transient provider failures (UIA COM errors mid-poll) are treated as
        "not yet" and retried; only a deadline expiry raises WaitTimeout.
        The element is registered in ONE snapshot when found, not one per
        poll, so a long wait does not bloat the state manager.
        """
        _validate_wait_args(timeout, interval)
        deadline = time.monotonic() + timeout
        while True:
            raw: list[Element] = []
            try:
                raw = self._capture()
                els = Locator(raw).find(
                    role=role,
                    name=name,
                    automation_id=automation_id,
                    parent_ref=parent_ref,
                    enabled=enabled,
                )
            except ProviderError:
                els = []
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
                raise WaitTimeout(
                    f"Element role={role!r} name={name!r} aid={automation_id!r} "
                    f"not found within {timeout}s"
                ) from None
            time.sleep(interval)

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
            try:
                els = Locator(w._capture()).find(
                    role=element.element.role,
                    name=element.element.name,
                    automation_id=element.element.automation_id,
                )
            except ProviderError:
                return False
            if not els:
                return True
            # Still present: hidden only if every match is offscreen.
            return all(e.offscreen for e in els)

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
                resolved = w._state.resolve(element.element.ref, w.window_id, lambda: w._capture())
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
                resolved = w._state.resolve(element.element.ref, w.window_id, lambda: w._capture())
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
        last = _fingerprint(self)
        last_changed = time.monotonic()
        while time.monotonic() < deadline:
            time.sleep(interval)
            now = time.monotonic()
            try:
                cur = _fingerprint(self)
            except ProviderError:
                continue
            if cur != last:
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
                resolved = w._state.resolve(element.element.ref, w.window_id, lambda: w._capture())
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
            resolved = self._state.resolve(
                element.element.ref, self.window_id, lambda: self._capture()
            )
            return state in resolved.states
        except (ProviderError, StaleRefError):
            return False

    def verify_visible(self, element: ElementHandle) -> bool:
        """Check (once, no retry) that the element is onscreen."""
        try:
            resolved = self._state.resolve(
                element.element.ref, self.window_id, lambda: self._capture()
            )
            return not resolved.offscreen
        except (ProviderError, StaleRefError):
            return False

    def batch(self, steps: list[dict], *, on_error: str = "stop") -> dict:
        """Execute multiple actions in one call.

        Each step is a dict with keys:
          - ``action``: one of the supported batch actions (see below)
          - ``ref``: element ref (for element actions/waits/verifies)
          - ``locator``: optional dict with role/name/automation_id to
            resolve an element at execution time instead of using a ref
          - ``id``: optional step identifier echoed in results
          - ``verify``: optional — verify_value/verify_state/verify_visible
            after the action and include the result in the output

        Supported action categories:

        **Element actions** (require ``ref`` or ``locator``):
        click_element, set_value (``value``), get_value, toggle, select,
        expand, collapse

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
        screenshot (returns image data in the result),
        observe (returns elements)

        **Verify actions**:
        verify_value (``ref``, ``expected``),
        verify_state (``ref``, ``state``),
        verify_visible (``ref``)

        ``on_error`` controls what happens when a step fails:
        - ``stop`` (default): stop executing, remaining steps are not run
        - ``continue``: continue executing remaining steps
        - ``abort``: stop and mark remaining steps as ``skipped``

        Returns a dict with:
        - ``status``: overall status (success, failed, aborted)
        - ``total_steps``: number of steps in the input
        - ``completed_steps``: steps that were executed (including failures)
        - ``failed_steps``: count of failed steps
        - ``results``: per-step result dicts

        Each result dict has:
        - ``step``: index, ``id``: step id if provided, ``action``: action name
        - ``status``: success, failed, verification_failed, skipped
        - ``action_ok``: whether the action itself succeeded
        - ``verification``: ``{"performed": bool, "passed": bool}`` if verify was requested
        - ``error``: error message if failed
        - ``value``: for get_value
        - ``image``: base64 PNG for screenshot
        - ``elements``: for observe
        """
        if on_error not in _VALID_ON_ERROR:
            raise ValueError(f"on_error must be one of {sorted(_VALID_ON_ERROR)}, got {on_error!r}")
        errors = self._validate_batch_steps(steps)
        if errors:
            return {
                "status": "failed",
                "total_steps": len(steps),
                "completed_steps": 0,
                "failed_steps": 0,
                "results": [],
                "validation_errors": errors,
            }

        results: list[dict] = []
        failed = 0
        aborted = False
        for i, step in enumerate(steps):
            if aborted:
                results.append(
                    {
                        "step": i,
                        "id": step.get("id"),
                        "action": step.get("action", ""),
                        "status": "skipped",
                    }
                )
                continue

            result = self._execute_batch_step(i, step)
            results.append(result)
            if result["status"] != "success":
                failed += 1
                if on_error == "stop":
                    break
                elif on_error == "abort":
                    aborted = True

        completed = len(results)
        skipped = sum(1 for r in results if r["status"] == "skipped")
        if aborted:
            status = "aborted"
        elif failed > 0:
            status = "failed"
        else:
            status = "success"
        return {
            "status": status,
            "total_steps": len(steps),
            "completed_steps": completed - skipped,
            "failed_steps": failed,
            "results": results,
        }

    def _validate_batch_steps(self, steps: list[dict]) -> list[str]:
        """Pre-validate all steps before executing any. Returns list of error strings."""
        errors: list[str] = []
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
            if action not in _BATCH_ALL_ACTIONS:
                errors.append(
                    f"step {i}: unknown action {action!r}. Supported: {sorted(_BATCH_ALL_ACTIONS)}"
                )
                continue
            required = _BATCH_REQUIRED.get(action, frozenset())
            for key in required:
                if key not in step:
                    errors.append(f"step {i}: action {action!r} requires {key!r}")
            needs_ref = (
                action in _BATCH_ELEMENT_ACTIONS
                or action in _BATCH_ELEMENT_WAIT_ACTIONS
                or action in _BATCH_VERIFY_ACTIONS
            )
            if needs_ref and "ref" not in step and "locator" not in step:
                if action == "wait_for_element":
                    if not any(k in step for k in ("role", "name", "automation_id")):
                        errors.append(
                            f"step {i}: action {action!r} requires 'ref', 'locator', "
                            "or role/name/automation_id"
                        )
                else:
                    errors.append(f"step {i}: action {action!r} requires 'ref' or 'locator'")
            verify = step.get("verify")
            if verify is not None and verify not in _VALID_VERIFY_TYPES:
                errors.append(
                    f"step {i}: verify must be one of {sorted(_VALID_VERIFY_TYPES)}, got {verify!r}"
                )
            if verify is not None and verify in ("value", "state") and "expected" not in step:
                errors.append(f"step {i}: verify={verify!r} requires 'expected'")
        return errors

    def _resolve_batch_ref(self, step: dict, action: str) -> ElementHandle:
        """Resolve a ref or locator to an ElementHandle for batch steps."""
        ref = step.get("ref")
        if ref:
            el = self._state.get_element(ref)
            return ElementHandle(self, el)
        locator = step.get("locator")
        if locator:
            return self.find(
                role=locator.get("role"),
                name=locator.get("name"),
                automation_id=locator.get("automation_id"),
            )
        if action == "wait_for_element":
            return self.find(
                role=step.get("role"),
                name=step.get("name"),
                automation_id=step.get("automation_id"),
            )
        raise ProviderError(f"Action {action!r} requires 'ref' or 'locator'")

    def _execute_batch_step(self, i: int, step: dict) -> dict:
        """Execute a single batch step and return its result dict."""
        action = step.get("action", "")
        step_id = step.get("id")
        result: dict = {
            "step": i,
            "id": step_id,
            "action": action,
            "status": "failed",
            "action_ok": False,
        }
        try:
            self._run_batch_action(action, step, result)
            result["action_ok"] = True
            result["status"] = "success"
            verify = step.get("verify")
            if verify:
                handle = result.pop("_handle", None)
                if handle is None and action in _BATCH_ELEMENT_ACTIONS:
                    ref = step.get("ref")
                    if ref:
                        el = self._state.get_element(ref)
                        handle = ElementHandle(self, el)
                if handle is not None:
                    if verify == "value":
                        passed = self.verify_value(handle, step["expected"])
                    elif verify == "state":
                        passed = self.verify_state(handle, step["expected"])
                    elif verify == "visible":
                        passed = self.verify_visible(handle)
                    else:
                        passed = False
                    result["verification"] = {"performed": True, "passed": passed}
                    if not passed:
                        result["status"] = "verification_failed"
                else:
                    result["verification"] = {"performed": False, "passed": False}
                    result["verification_error"] = "no element handle available for verify"
        except Exception as exc:
            result["error"] = str(exc)
        result.pop("_handle", None)
        return result

    def _run_batch_action(self, action: str, step: dict, result: dict) -> None:
        """Dispatch a single batch action. May set keys on result."""
        if action in _BATCH_ELEMENT_ACTIONS:
            handle = self._resolve_batch_ref(step, action)
            result["_handle"] = handle
            if action == "click_element":
                handle.click()
            elif action == "set_value":
                handle.set_value(step["value"])
            elif action == "get_value":
                result["value"] = handle.get_value()
            elif action == "toggle":
                handle.toggle()
            elif action == "select":
                handle.select()
            elif action == "expand":
                handle.expand()
            elif action == "collapse":
                handle.collapse()
        elif action in _BATCH_INPUT_ACTIONS:
            desktop = self._desktop
            if action == "type_text":
                desktop.type_text(step["text"])
            elif action == "keypress":
                desktop.press_key(step["key"])
            elif action == "hotkey":
                desktop.hotkey(*step["keys"])
            elif action == "click":
                desktop.click(step["x"], step["y"], button=step.get("button", "left"))
            elif action == "double_click":
                desktop.double_click(step["x"], step["y"])
            elif action == "right_click":
                desktop.right_click(step["x"], step["y"])
            elif action == "scroll":
                desktop.scroll(step["x"], step["y"], dx=step.get("dx", 0), dy=step.get("dy", 0))
            elif action == "drag":
                desktop.drag(
                    Point(step["start_x"], step["start_y"]),
                    Point(step["end_x"], step["end_y"]),
                    button=step.get("button", "left"),
                )
        elif action in _BATCH_WAIT_ACTIONS:
            timeout = step.get("timeout", 10.0)
            interval = step.get("interval", 0.25)
            if action == "wait_for_element":
                handle = self.wait_for_element(
                    role=step.get("role") or step.get("locator", {}).get("role"),
                    name=step.get("name") or step.get("locator", {}).get("name"),
                    automation_id=step.get("automation_id")
                    or step.get("locator", {}).get("automation_id"),
                    timeout=timeout,
                    interval=interval,
                )
                result["_handle"] = handle
                result["element"] = handle.element.to_dict()
            elif action == "wait_for_hidden":
                handle = self._resolve_batch_ref(step, action)
                result["hidden"] = self.wait_for_hidden(handle, timeout=timeout, interval=interval)
            elif action == "wait_for_enabled":
                handle = self._resolve_batch_ref(step, action)
                result["enabled"] = self.wait_for_enabled(
                    handle, timeout=timeout, interval=interval
                )
            elif action == "wait_for_state":
                handle = self._resolve_batch_ref(step, action)
                result["has_state"] = self.wait_for_state(
                    handle, step["state"], timeout=timeout, interval=interval
                )
            elif action == "wait_for_state_change":
                handle = self._resolve_batch_ref(step, action)
                result["transitioned"] = self.wait_for_state_change(
                    handle, step["from_state"], step["to_state"], timeout=timeout, interval=interval
                )
            elif action == "wait_for_value":
                handle = self._resolve_batch_ref(step, action)
                result["value_matches"] = self.wait_for_value(
                    handle, step["expected"], timeout=timeout, interval=interval
                )
            elif action == "wait_for_stable":
                settle = step.get("settle", 0.5)
                result["stable"] = self.wait_for_stable(
                    timeout=timeout, interval=interval, settle=settle
                )
            elif action == "wait_for_active":
                result["active"] = self.wait_for_active(timeout=timeout, interval=interval)
        elif action in _BATCH_OBSERVE_ACTIONS:
            if action == "screenshot":
                import base64

                shot = self.screenshot()
                result["image"] = base64.b64encode(shot.png_bytes).decode("ascii")
                result["rect"] = {
                    "left": shot.rect.left,
                    "top": shot.rect.top,
                    "width": shot.rect.width,
                    "height": shot.rect.height,
                }
            elif action == "observe":
                obs = self.observe()
                result["elements"] = obs["elements"]
                result["snapshot_id"] = obs["snapshot_id"]
                result["truncated"] = obs["truncated"]
        elif action in _BATCH_VERIFY_ACTIONS:
            handle = self._resolve_batch_ref(step, action)
            result["_handle"] = handle
            if action == "verify_value":
                result["verified"] = self.verify_value(handle, step["expected"])
            elif action == "verify_state":
                result["verified"] = self.verify_state(handle, step["state"])
            elif action == "verify_visible":
                result["verified"] = self.verify_visible(handle)


class Desktop:
    def __init__(self, provider: DesktopProvider | None = None) -> None:
        if provider is None:
            from python_computer_use.providers import create_provider

            provider = create_provider()
        self._provider = provider
        self._state = StateManager()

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
                time.sleep(interval)

    def wait_for_window_closed(
        self,
        window_id: str,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        """Poll until the window with *window_id* is gone (closed or hidden).

        Returns True when the window no longer exists, False on timeout.
        """
        _validate_wait_args(timeout, interval)

        def _check() -> bool:
            try:
                self._provider.get_window_info(window_id)
                return False
            except (ElementNotFoundError, ProviderError):
                return True

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _check():
                return True
            time.sleep(interval)
        return _check()

    # --- Raw input / vision (desktop-level) --------------------------------

    def screenshot(self, region: Rect | None = None) -> Screenshot:
        return self._provider.screenshot(region)

    def click(self, x: int, y: int, *, button: str = "left") -> None:
        self._provider.click(x, y, button=button)

    def double_click(self, x: int, y: int) -> None:
        self._provider.double_click(x, y)

    def right_click(self, x: int, y: int) -> None:
        self._provider.right_click(x, y)

    def hotkey(self, *keys: str) -> None:
        self._provider.hotkey(*keys)

    def drag(self, start: Point, end: Point, *, button: str = "left") -> None:
        self._provider.drag(start, end, button=button)

    def type_text(self, text: str) -> None:
        self._provider.type_text(text)

    def press_key(self, key: str) -> None:
        self._provider.press_key(key)

    def scroll(self, x: int, y: int, *, dx: int = 0, dy: int = 0) -> None:
        self._provider.scroll(x, y, dx=dx, dy=dy)
