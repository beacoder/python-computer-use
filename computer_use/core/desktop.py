from __future__ import annotations

import time

from computer_use.core.locator import Locator
from computer_use.core.state import StateManager
from computer_use.core.types import Element, Point, Rect, Screenshot, WindowInfo
from computer_use.providers.base import (
    DesktopProvider,
    ElementNotFoundError,
)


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
        return self._provider.capture_tree(self.window_id)

    def observe(
        self,
        *,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> dict:
        raw = self._provider.capture_tree(
            self.window_id,
            max_depth=max_depth,
            max_elements=max_elements,
            include_offscreen=include_offscreen,
        )
        snap = self._state.new_snapshot(self.window_id, raw)
        return {
            "window": self._info.title,
            "window_id": self.window_id,
            "snapshot_id": snap.snapshot_id,
            "element_count": len(snap.elements),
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

    def screenshot(self, region: Rect | None = None) -> Screenshot:
        return self._provider.screenshot(region)

    def wait_until(
        self,
        predicate,
        *,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate(self):
                return True
            time.sleep(interval)
        return predicate(self)


class Desktop:
    def __init__(self, provider: DesktopProvider | None = None) -> None:
        if provider is None:
            from computer_use.providers import create_provider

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

    # --- Raw input / vision (desktop-level) --------------------------------

    def screenshot(self, region: Rect | None = None) -> Screenshot:
        return self._provider.screenshot(region)

    def click(self, x: int, y: int, *, button: str = "left") -> None:
        self._provider.click(x, y, button=button)

    def double_click(self, x: int, y: int) -> None:
        self._provider.double_click(x, y)

    def drag(self, start: Point, end: Point, *, button: str = "left") -> None:
        self._provider.drag(start, end, button=button)

    def type_text(self, text: str) -> None:
        self._provider.type_text(text)

    def press_key(self, key: str) -> None:
        self._provider.press_key(key)

    def scroll(self, x: int, y: int, *, dx: int = 0, dy: int = 0) -> None:
        self._provider.scroll(x, y, dx=dx, dy=dy)
