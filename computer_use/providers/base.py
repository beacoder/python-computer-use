from __future__ import annotations

import abc
from typing import Any

from computer_use.core.types import (
    Element,
    Point,
    Rect,
    Screenshot,
    WindowInfo,
)


class ProviderError(RuntimeError):
    pass


class ElementNotFoundError(ProviderError):
    pass


class StaleRefError(ProviderError):
    pass


class DesktopProvider(abc.ABC):
    """Platform backend. Core logic never touches OS APIs directly."""

    @property
    @abc.abstractmethod
    def platform_name(self) -> str: ...

    # --- Windows -----------------------------------------------------------

    @abc.abstractmethod
    def list_windows(self) -> list[WindowInfo]: ...

    @abc.abstractmethod
    def get_active_window(self) -> WindowInfo | None: ...

    @abc.abstractmethod
    def get_window_info(self, window_id: str) -> WindowInfo: ...

    @abc.abstractmethod
    def activate_window(self, window_id: str) -> None: ...

    # --- Accessibility -----------------------------------------------------

    @abc.abstractmethod
    def capture_tree(
        self,
        window_id: str,
        *,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> list[Element]:
        """Return a flat list of elements (parent_ref links the tree)."""

    @abc.abstractmethod
    def click_element(self, element: Element) -> None: ...

    @abc.abstractmethod
    def set_value(self, element: Element, value: str) -> None: ...

    # --- Vision ------------------------------------------------------------

    @abc.abstractmethod
    def screenshot(self, region: Rect | None = None) -> Screenshot: ...

    # --- Input -------------------------------------------------------------

    @abc.abstractmethod
    def click(self, x: int, y: int, *, button: str = "left") -> None: ...

    @abc.abstractmethod
    def double_click(self, x: int, y: int) -> None: ...

    @abc.abstractmethod
    def drag(self, start: Point, end: Point, *, button: str = "left") -> None: ...

    @abc.abstractmethod
    def type_text(self, text: str) -> None: ...

    @abc.abstractmethod
    def press_key(self, key: str) -> None: ...

    @abc.abstractmethod
    def scroll(self, x: int, y: int, *, dx: int = 0, dy: int = 0) -> None: ...

    def get_screen_bounds(self) -> list[Rect]:
        return [self.screenshot().rect]

    def to_dict(self) -> dict[str, Any]:
        return {"platform": self.platform_name}
