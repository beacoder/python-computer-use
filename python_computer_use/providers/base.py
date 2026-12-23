from __future__ import annotations

import abc
import time
from collections.abc import Callable
from typing import Any

from python_computer_use.core.types import (
    Element,
    Monitor,
    Point,
    Rect,
    Screenshot,
    TreeCapture,
    WindowInfo,
)


class ProviderError(RuntimeError):
    pass


class ElementNotFoundError(ProviderError):
    pass


class StaleRefError(ProviderError):
    pass


class ProviderUnavailableError(ProviderError):
    """No usable provider: unsupported platform, or the automation backend failed to start."""


class ElementDisabledError(ProviderError):
    """The element stayed disabled, so the action was not attempted."""


class WindowNotFoundError(ElementNotFoundError):
    """The window_id is unknown, or its window is closed or hidden."""


class NotForegroundError(ProviderError):
    """Input would go to another window, so it was not sent."""


class OutcomeUnknownError(ProviderError):
    """An action was issued but errored on return; it may have taken effect. Never retry blindly."""


class OperationCancelled(Exception):
    """The caller cancelled a running call. Not a ProviderError, so waits don't swallow it."""


class SearchCapError(ElementNotFoundError):
    """The element search hit its size/time cap: "not found" is not proven."""


class AmbiguousElementError(ProviderError):
    """Raised when a re-locate matches multiple live elements.

    Silently picking the first match would let a stale ref act on the wrong
    control (e.g. two buttons both named "OK"); failing loudly is safer.
    """

    pass


class WaitTimeout(ProviderError):
    """Raised when a wait_until/poll condition is not met within the deadline."""

    pass


def retry(
    fn: Callable[[], Any],
    *,
    attempts: int = 3,
    delay: float = 0.1,
    backoff: float = 2.0,
    exceptions: type[Exception] | tuple[type[Exception], ...] = Exception,
) -> Any:
    """Retry *fn* on transient failures.

    UIA COM calls can fail spuriously (element detaches mid-call, RPC timeout).
    This wrapper retries with exponential backoff.  The last exception is
    re-raised if all attempts are exhausted.
    """
    last_exc: Exception | None = None
    wait = delay
    for i in range(attempts):
        try:
            return fn()
        except exceptions as exc:
            last_exc = exc
            if i < attempts - 1:
                time.sleep(wait)
                wait *= backoff
    assert last_exc is not None
    raise last_exc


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
    ) -> TreeCapture:
        """Return the window's element tree (parent_ref links the hierarchy).

        ``TreeCapture.truncated`` is True when the walk hit ``max_elements``
        or ``max_depth`` before the tree was exhausted.
        """

    @abc.abstractmethod
    def click_element(self, element: Element) -> None: ...

    @abc.abstractmethod
    def set_value(self, element: Element, value: str) -> None: ...

    @abc.abstractmethod
    def get_value(self, element: Element) -> str: ...

    @abc.abstractmethod
    def toggle(self, element: Element) -> None: ...

    @abc.abstractmethod
    def select(self, element: Element) -> None: ...

    @abc.abstractmethod
    def expand(self, element: Element) -> None: ...

    @abc.abstractmethod
    def collapse(self, element: Element) -> None: ...

    def scroll_into_view(self, element: Element) -> None:
        """Scroll the element into view. Optional: raise NotImplementedError."""
        raise NotImplementedError

    @abc.abstractmethod
    def get_children(self, element: Element, limit: int | None = None) -> list[Element]:
        """Return the direct children of *element* (at most *limit*) as a flat list.

        Unlike ``capture_tree`` this is a targeted query: it re-resolves the
        element by identity and walks only one level down, so it stays cheap
        on deep trees (menus, list views) where a full capture is wasteful.
        """

    # --- Vision ------------------------------------------------------------

    @abc.abstractmethod
    def screenshot(
        self,
        region: Rect | None = None,
        *,
        max_width: int = 0,
        image_format: str = "png",
        quality: int = 85,
    ) -> Screenshot:
        """Capture the screen.

        ``region=None`` captures the ENTIRE virtual desktop (all monitors).
        ``region`` is an arbitrary rect in virtual-desktop coordinates.

        Image size/encoding options (all optional; defaults keep the exact
        pre-existing behaviour — native resolution, lossless PNG):
        - ``max_width``: downscale the encoded image so its width is at most
          this many pixels (0 = no limit). ``Screenshot.scale`` reports the
          ratio; ``Screenshot.rect`` stays in virtual-desktop coordinates so
          click coordinates never need rescaling.
        - ``image_format``: ``"png"`` (default, lossless — best for UI text)
          or ``"jpeg"`` (much smaller for photo-heavy content).
        - ``quality``: JPEG quality 1-100 (ignored for PNG).

        Coordinate conventions (all providers must follow these):
        - Screen coordinates live in the VIRTUAL DESKTOP space: (0, 0) is
          the top-left of the PRIMARY monitor. Monitors left of the primary
          have negative left/top; monitors below have larger top.
        - Coordinates are PHYSICAL pixels (providers set per-monitor DPI
          awareness), so window rects from ``get_window_info`` can be passed
          straight to ``screenshot`` without scaling conversion.
        """

    # --- Input -------------------------------------------------------------

    # Mouse ``method``: "input" (real mouse) or "message" (posted, often ignored).

    @abc.abstractmethod
    def click(self, x: int, y: int, *, button: str = "left", method: str = "input") -> None: ...

    @abc.abstractmethod
    def double_click(self, x: int, y: int, *, method: str = "input") -> None: ...

    @abc.abstractmethod
    def right_click(self, x: int, y: int, *, method: str = "input") -> None:
        """Right-click at screen coordinates (context menus).

        Separate from ``click(button="right")`` so the common case reads
        clearly and providers can special-case context-menu timing.
        """

    @abc.abstractmethod
    def hotkey(self, *keys: str) -> None:
        """Press several keys together, e.g. ``hotkey("ctrl", "shift", "s")``.

        ``press_key`` already accepts ``"ctrl+s"``; this is the variadic form
        so callers can build combinations programmatically without string
        concatenation.
        """

    @abc.abstractmethod
    def drag(
        self, start: Point, end: Point, *, button: str = "left", method: str = "input"
    ) -> None: ...

    @abc.abstractmethod
    def type_text(self, text: str) -> str:
        """Type *text* into the focused control.

        ``\\n`` must behave like pressing Enter (newline), ``\\r\\n``/``\\r``
        normalize to one newline, and ``\\t`` like Tab, so multi-line text
        arrives as multiple lines instead of being flattened or dropped.

        Returns the text that was ACTUALLY typed. Providers may adapt the
        input (e.g. dropping a list marker the editor already auto-inserted
        after Enter); callers that verify by readback must compare against
        this value, not the original.
        """

    @abc.abstractmethod
    def press_key(self, key: str) -> None: ...

    def focused_control(self) -> dict[str, Any] | None:
        """Describe the control that currently has keyboard focus, or None.

        Optional capability — the default returns None so a provider that
        cannot introspect focus stays valid. Providers that implement it
        return at least ``{"role", "name", "automation_id"}`` and, when the
        focused control exposes a value pattern, ``"value"`` (the text an
        agent is about to overwrite or has just typed into).
        """
        return None

    def focus_contains(self, element: Element) -> bool | None:
        """Whether keyboard focus is on *element* or one of its descendants.

        Optional capability: default returns None (unverified, not failure).
        """
        return None

    def read_element(self, element: Element) -> Element:
        """Re-read one element's live state (states, value, rect) without a tree walk.

        Optional capability: raise NotImplementedError and callers fall back to
        a tree walk. Must fail like the actions do: ElementNotFoundError when it
        is gone, AmbiguousElementError when identical controls can't be told apart.
        """
        raise NotImplementedError

    def find_elements(
        self,
        window_id: str,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        include_offscreen: bool = False,
        max_results: int = 3000,
    ) -> list[Element]:
        """Search the window for matching elements inside the target app.

        Optional capability: raise NotImplementedError and callers fall back to
        a tree walk plus filtering. Matches are exact; results carry no parent link.
        """
        raise NotImplementedError

    def owner_window_id(self, window_id: str) -> str | None:
        """The window that owns *window_id* (a dialog's parent window), or None.

        Optional capability; the default reports no owner.
        """
        return None

    # --- Monitors / placement ----------------------------------------------

    def list_monitors(self) -> list[Monitor]:
        """The physical monitors of the virtual desktop.

        Optional capability: raise NotImplementedError and callers treat the
        host as single-monitor (no automatic window relocation). ``rect`` is
        in virtual-desktop coordinates like every other screen rect.
        """
        raise NotImplementedError

    def move_window(self, window_id: str, rect: Rect, *, maximize: bool | None = None) -> None:
        """Move/resize *window_id* to *rect* (virtual-desktop coordinates).

        Optional capability: raise NotImplementedError and callers skip the
        relocation. ``maximize=None`` keeps the window's current maximize
        state; True leaves it maximized on the new monitor, False restored.
        Must raise ProviderError when the OS refuses the move so callers can
        report it instead of assuming the window moved.
        """
        raise NotImplementedError

    def restored_rect(self, window_id: str) -> Rect:
        """The window's restored rect (differs from the live one when min/maximized).

        Optional capability: raise NotImplementedError and callers use the live rect.
        """
        raise NotImplementedError

    def terminal_window_id(self) -> str | None:
        """The window of the terminal/IDE hosting this process, or None.

        Optional capability: used to find the monitor the user is watching
        (so a controlled window can be moved off it). Providers walk their own
        process ancestry; the default reports nothing.
        """
        return None

    @abc.abstractmethod
    def scroll(
        self, x: int, y: int, *, dx: int = 0, dy: int = 0, method: str = "input"
    ) -> None: ...

    def to_dict(self) -> dict[str, Any]:
        return {"platform": self.platform_name}
