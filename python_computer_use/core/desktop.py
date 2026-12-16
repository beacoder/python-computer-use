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

    def batch(self, steps: list[dict]) -> list[dict]:
        """Execute multiple element actions in one call.

        Each step is a dict with keys:
          - ``action``: one of click, set_value, toggle, select, expand, collapse, get_value
          - ``ref``: element ref (from a prior observe/find)
          - ``value``: required for set_value
          - ``verify``: optional — if set, verify_value/verify_state/verify_visible
            after the action and include the result in the output

        Returns a list of per-step result dicts.  A step failure does not
        abort the batch; the error is captured in the result.
        """
        results: list[dict] = []
        for i, step in enumerate(steps):
            action = step.get("action", "")
            ref = step.get("ref", "")
            result: dict = {"step": i, "action": action, "ref": ref}
            try:
                el = self._state.get_element(ref)
                handle = ElementHandle(self, el)
                if action == "click":
                    handle.click()
                elif action == "set_value":
                    handle.set_value(step["value"])
                elif action == "toggle":
                    handle.toggle()
                elif action == "select":
                    handle.select()
                elif action == "expand":
                    handle.expand()
                elif action == "collapse":
                    handle.collapse()
                elif action == "get_value":
                    result["value"] = handle.get_value()
                else:
                    raise ProviderError(f"Unknown batch action: {action!r}")
                result["ok"] = True
                verify = step.get("verify")
                if verify:
                    if verify == "value":
                        result["verified"] = self.verify_value(handle, step["expected"])
                    elif verify == "state":
                        result["verified"] = self.verify_state(handle, step["expected"])
                    elif verify == "visible":
                        result["verified"] = self.verify_visible(handle)
            except Exception as exc:
                result["ok"] = False
                result["error"] = str(exc)
            results.append(result)
        return results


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
