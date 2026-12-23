"""ElementHandle: a located element bound to a window."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from python_computer_use.core.types import Element
from python_computer_use.providers.base import ProviderError

if TYPE_CHECKING:
    from python_computer_use.core.desktop import Window


class ElementHandle:
    """A located element bound to a window. Actions re-resolve before acting.

    ``capture`` optionally overrides how the element is re-located: a
    zero-arg-or-fresh-keyword callable returning ``list[Element]``. Batch
    execution passes a cache-backed capture here so repeated actions in one
    batch do not re-walk the whole UIA tree (the provider still re-locates
    the live control by identity+RuntimeId at act time, so a cached tree
    cannot cause acting on a gone element — it fails loudly instead).
    """

    def __init__(
        self, window: Window, element: Element, capture: Callable[..., list[Element]] | None = None
    ) -> None:
        self._window = window
        self._element = element
        self._capture_fn = capture

    @property
    def element(self) -> Element:
        return self._element

    def _resolved(self, fresh: bool = False) -> Element:
        live = self._window._read(self._element.ref)
        if live is not None:
            return live
        capture_fn = self._capture_fn
        # The batch cache holds onscreen elements only; offscreen refs walk fresh.
        if capture_fn is not None and not self._element.offscreen:
            return self._window._state.resolve(
                self._element.ref,
                self._window.window_id,
                lambda: capture_fn(fresh=fresh),
            )
        return self._window._resolve(self._element.ref)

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

    def scroll_into_view(self) -> None:
        try:
            self._window._provider.scroll_into_view(self._resolved())
        except NotImplementedError:
            raise ProviderError("this provider cannot scroll elements into view") from None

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
