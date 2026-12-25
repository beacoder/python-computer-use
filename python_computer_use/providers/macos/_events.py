"""CGEvent input: mouse buttons, key and text events."""

from __future__ import annotations

from python_computer_use.core.keys import utf16_units
from python_computer_use.core.types import Point
from python_computer_use.providers._common import uses_messages
from python_computer_use.providers.base import ProviderError
from python_computer_use.providers.macos._frameworks import Quartz


def _mouse_events(button: str) -> tuple[int, int, int, int]:
    """(CG button, down, up, dragged) event types for *button*.

    Unknown buttons raise: silently treating "middle" as left would perform
    a different action than the caller asked for.
    """
    if button == "left":
        return (
            Quartz.kCGMouseButtonLeft,
            Quartz.kCGEventLeftMouseDown,
            Quartz.kCGEventLeftMouseUp,
            Quartz.kCGEventLeftMouseDragged,
        )
    if button == "right":
        return (
            Quartz.kCGMouseButtonRight,
            Quartz.kCGEventRightMouseDown,
            Quartz.kCGEventRightMouseUp,
            Quartz.kCGEventRightMouseDragged,
        )
    if button == "middle":
        return (
            Quartz.kCGMouseButtonCenter,
            Quartz.kCGEventOtherMouseDown,
            Quartz.kCGEventOtherMouseUp,
            Quartz.kCGEventOtherMouseDragged,
        )
    raise ProviderError(f"unknown mouse button {button!r} (left|right|middle)")


def _check_method(method: str) -> None:
    # "message" (posted window messages) has no macOS equivalent; both
    # methods deliver real CGEvent input, which moves the cursor.
    uses_messages(method)


def _post_mouse(p: Point, event_type: int, button: int, click_state: int = 0) -> None:
    event = Quartz.CGEventCreateMouseEvent(None, event_type, (float(p.x), float(p.y)), button)
    if event is None:
        raise ProviderError("CGEventCreateMouseEvent returned None")
    if click_state:
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, click_state)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _post_key(code: int, down: bool, flags: int = 0) -> None:
    event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
    if event is None:
        raise ProviderError("CGEventCreateKeyboardEvent returned None")
    # Always set: an event from a NULL source otherwise inherits the session's
    # current modifier state, so a key-up or plain key could carry a held Cmd.
    Quartz.CGEventSetFlags(event, flags)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _post_text(ch: str, flags: int = 0) -> None:
    # The length is in UTF-16 units: an emoji above U+FFFF is a surrogate pair,
    # and len(ch) == 1 would send only its first half.
    length = len(utf16_units(ch))
    # Both events are built before either is posted, so a failure cannot
    # leave the key down.
    events = []
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
        if event is None:
            raise ProviderError("CGEventCreateKeyboardEvent returned None")
        Quartz.CGEventKeyboardSetUnicodeString(event, length, ch)
        Quartz.CGEventSetFlags(event, flags)
        events.append(event)
    for event in events:
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
