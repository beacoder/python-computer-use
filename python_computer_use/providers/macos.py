"""macOS Accessibility (AX) provider.

Drives the UI through the macOS Accessibility API (PyObjC) and CGEvent.
Requires Accessibility permission in System Settings → Privacy & Security.

Coordinates are in POINTS, not physical pixels: AX, CGEvent and mss all use
the same point space on macOS, so rects pass straight through. This differs
from the Windows provider, where the space is physical pixels.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import time
from collections import OrderedDict
from collections.abc import Iterator
from typing import Any

from PIL import Image

from python_computer_use.core.keys import utf16_units
from python_computer_use.core.types import (
    MOUSE_METHODS,
    Element,
    Monitor,
    Point,
    Rect,
    Screenshot,
    TreeCapture,
    WindowInfo,
)
from python_computer_use.providers.base import (
    AmbiguousElementError,
    DesktopProvider,
    ElementNotFoundError,
    OutcomeUnknownError,
    ProviderError,
    ProviderUnavailableError,
    SearchCapError,
    WindowNotFoundError,
)

try:
    import AppKit  # type: ignore[import-not-found]
    import ApplicationServices as AX  # type: ignore[import-not-found]
    import CoreFoundation  # type: ignore[import-not-found]
    import Quartz  # type: ignore[import-not-found]
except ImportError as exc:  # pragma: no cover
    raise ProviderUnavailableError(
        f"PyObjC frameworks unavailable: {exc}. Install pyobjc: pip install pyobjc"
    ) from exc

# AXRole → engine role, matching the Windows control-type names where an
# equivalent exists so agents can filter on the same vocabulary.
_AX_ROLE_MAP: dict[str, str] = {
    "AXButton": "button",
    "AXCheckBox": "checkbox",
    "AXRadioButton": "radiobutton",
    "AXPopUpButton": "combobox",
    "AXComboBox": "combobox",
    "AXTextField": "edit",
    "AXTextArea": "edit",
    "AXStaticText": "text",
    "AXImage": "image",
    "AXLink": "hyperlink",
    "AXSlider": "slider",
    "AXProgressIndicator": "progressbar",
    "AXMenu": "menu",
    "AXMenuBar": "menubar",
    "AXMenuItem": "menuitem",
    "AXList": "list",
    "AXOutline": "tree",
    "AXOutlineRow": "treeitem",
    "AXRow": "dataitem",
    "AXCell": "dataitem",
    "AXTable": "datagrid",
    "AXTabGroup": "tab",
    "AXTab": "tabitem",
    "AXScrollBar": "scrollbar",
    "AXToolbar": "toolbar",
    "AXGroup": "group",
    "AXSheet": "window",
    "AXWindow": "window",
    "AXDrawer": "pane",
    "AXMenuButton": "menubutton",
    "AXSplitGroup": "splitter",
    "AXSplitter": "separator",
    "AXBrowser": "browser",
    "AXColumn": "column",
    "AXIncrementor": "spinner",
    "AXStepper": "spinner",
    "AXBusyIndicator": "progressbar",
    "AXHelpTag": "tooltip",
    "AXPopover": "popover",
    "AXSecureTextField": "securetextfield",
    "AXSearchField": "searchfield",
    "AXSwitch": "switch",
}

_AX_ACTION_PRESS = "AXPress"
_AX_ACTION_RAISE = "AXRaise"
_AX_ACTION_EXPAND = "AXExpand"
_AX_ACTION_COLLAPSE = "AXCollapse"
_AX_ACTION_SCROLL_TO_VISIBLE = "AXScrollToVisible"

_AX_ROLE = "AXRole"
_AX_TITLE = "AXTitle"
_AX_VALUE = "AXValue"
_AX_DESCRIPTION = "AXDescription"
_AX_HELP = "AXHelp"
_AX_ENABLED = "AXEnabled"
_AX_POSITION = "AXPosition"
_AX_SIZE = "AXSize"
_AX_CHILDREN = "AXChildren"
_AX_SELECTED = "AXSelected"
_AX_EXPANDED = "AXExpanded"
_AX_IDENTIFIER = "AXIdentifier"
_AX_WINDOW_NUMBER = "AXWindowNumber"
_AX_TITLE_UI_ELEMENT = "AXTitleUIElement"
_AX_PARENT = "AXParent"
_AX_WINDOWS = "AXWindows"
_AX_FOCUSED_APP = "AXFocusedApplication"
_AX_FOCUSED_WINDOW = "AXFocusedWindow"
_AX_FOCUSED_ELEMENT = "AXFocusedUIElement"
_AX_MINIMIZED = "AXMinimized"
_AX_MAIN = "AXMain"
_AX_FRONTMOST = "AXFrontmost"
_AX_DISCLOSING = "AXDisclosing"
_AX_WINDOW = "AXWindow"
_AX_SUBROLE = "AXSubrole"
# Separate modal windows that belong to their app's main window (alerts), the
# macOS counterpart of a Windows owned dialog. Not AXFloatingWindow: a
# non-modal palette over the target would silently take the click.
_AX_DIALOG_SUBROLES = frozenset({"AXDialog", "AXSystemDialog"})

_TREE_TIMEOUT_S = 20.0
_LOCATE_TIMEOUT_S = 5.0
_LOCATE_MAX_ELEMENTS = 3000
_LOCATE_MAX_DEPTH = 100
_NODE_CACHE_MAX = 2048
_TYPE_LINE_DELAY_S = 0.02
_DRAG_MAX_STEPS = 25
_FOCUS_WALK_MAX = 64
_ANCESTOR_LIMIT = 12
# Per-message AX timeout. The default (~6s) lets one hung app stall every
# list_windows/tree call; set on the system-wide element it applies to all.
_AX_MESSAGING_TIMEOUT_S = 1.0

# AXError.h values. Kept as literals so the logic is testable without PyObjC.
_AX_ERROR_INVALID_ELEMENT = -25202
_AX_ERROR_CANNOT_COMPLETE = -25204
_AX_ERROR_ATTRIBUTE_UNSUPPORTED = -25205
_AX_ERROR_API_DISABLED = -25211
_AX_ERROR_NO_VALUE = -25212


# --- AX primitives -----------------------------------------------------------


_AX_ERROR_BRIDGE = -1  # PyObjC raised: no AX error code available


def _ax_read(element: Any, attr: str) -> tuple[int, Any]:
    """Read one AX attribute as (AX error code, value); 0 means success."""
    try:
        err, value = AX.AXUIElementCopyAttributeValue(element, attr, None)
    except Exception:
        return _AX_ERROR_BRIDGE, None
    return int(err), value


def _ax_get(element: Any, attr: str) -> tuple[bool, Any]:
    """Read one AX attribute; (False, None) when unsupported or gone."""
    err, value = _ax_read(element, attr)
    return err == 0, value


def _pid_alive(pid: int) -> bool:
    try:
        import psutil

        return bool(psutil.pid_exists(pid))
    except Exception:
        return True  # unknown: don't declare the window closed


def _ax_actions(element: Any) -> set[str]:
    try:
        err, names = AX.AXUIElementCopyActionNames(element, None)
    except Exception:
        return set()
    return set(names) if err == 0 and names else set()


def _ax_error(err: int) -> str:
    return {
        -25200: "failure",
        -25201: "illegal_argument",
        -25202: "invalid_ui_element",
        -25203: "invalid_ui_element_observer",
        -25204: "cannot_complete",
        -25205: "attribute_unsupported",
        -25206: "action_unsupported",
        -25207: "notification_unsupported",
        -25208: "not_implemented",
        -25209: "notification_already_registered",
        -25210: "notification_not_registered",
        -25211: "api_disabled",
        -25212: "no_value",
        -25213: "parameterized_attribute_unsupported",
        -25214: "not_enough_precision",
    }.get(err, f"error_{err}")


def _ax_perform(node: Any, action: str, element: Element) -> None:
    """Issue an AX action; raise OutcomeUnknownError when it may have taken effect.

    kAXErrorCannotComplete is what an app returns when the action ran but its
    reply timed out (typically a button that opened a modal alert or sheet),
    so it is not proof of failure. Other error codes mean the action was refused.
    """
    try:
        err = AX.AXUIElementPerformAction(node, action)
    except Exception as exc:
        raise OutcomeUnknownError(
            f"{action} on {element.role}/{element.name!r} raised "
            f"{type(exc).__name__}: {exc}; it may have taken effect"
        ) from exc
    if err == _AX_ERROR_CANNOT_COMPLETE:
        raise OutcomeUnknownError(
            f"{action} on {element.role}/{element.name!r} returned cannot_complete "
            "(the app did not answer in time); it may have taken effect"
        )
    if err != 0:
        raise ProviderError(f"{action} on {element.role}/{element.name!r} failed: {_ax_error(err)}")


def _ax_set(node: Any, attr: str, value: Any, element: Element, what: str) -> None:
    """Write an AX attribute with the same outcome rules as ``_ax_perform``."""
    try:
        err = AX.AXUIElementSetAttributeValue(node, attr, value)
    except Exception as exc:
        raise OutcomeUnknownError(
            f"{what} on {element.role}/{element.name!r} raised "
            f"{type(exc).__name__}: {exc}; it may have taken effect"
        ) from exc
    if err == _AX_ERROR_CANNOT_COMPLETE:
        raise OutcomeUnknownError(
            f"{what} on {element.role}/{element.name!r} returned cannot_complete "
            "(the app did not answer in time); it may have taken effect"
        )
    if err != 0:
        raise ProviderError(f"{what} on {element.role}/{element.name!r} failed: {_ax_error(err)}")


def _expand_attr(node: Any) -> str:
    """AXExpanded (combo boxes, menus) or AXDisclosing (outline rows)."""
    ok, _ = _ax_get(node, _AX_EXPANDED)
    if ok:
        return _AX_EXPANDED
    ok, _ = _ax_get(node, _AX_DISCLOSING)
    return _AX_DISCLOSING if ok else _AX_EXPANDED


def _ax_children(element: Any) -> list[Any]:
    return _ax_children_checked(element)[0]


# Errors that mean "this node has no children", not "the read failed".
_NO_CHILDREN_ERRORS = frozenset({0, _AX_ERROR_NO_VALUE, _AX_ERROR_ATTRIBUTE_UNSUPPORTED})


def _ax_children_checked(element: Any) -> tuple[list[Any], bool]:
    """(children, complete). complete=False: the read failed (timeout, busy
    app), so an empty list does not prove a leaf; walks must flag truncation."""
    err, children = _ax_read(element, _AX_CHILDREN)
    if err == _AX_ERROR_CANNOT_COMPLETE:  # one retry: a busy app often answers next time
        err, children = _ax_read(element, _AX_CHILDREN)
    if err == 0:
        return (list(children) if children else []), True
    return [], err in _NO_CHILDREN_ERRORS


def _ax_point(value: Any) -> tuple[float, float] | None:
    try:
        ok, point = AX.AXValueGetValue(value, AX.kAXValueCGPointType, None)
    except Exception:
        return None
    if not ok or point is None:
        return None
    try:
        return float(point.x), float(point.y)
    except AttributeError:
        try:
            return float(point[0]), float(point[1])
        except (TypeError, IndexError):
            return None


def _ax_size(value: Any) -> tuple[float, float] | None:
    try:
        ok, size = AX.AXValueGetValue(value, AX.kAXValueCGSizeType, None)
    except Exception:
        return None
    if not ok or size is None:
        return None
    try:
        return float(size.width), float(size.height)
    except AttributeError:
        try:
            return float(size[0]), float(size[1])
        except (TypeError, IndexError):
            return None


def _screen_rects() -> list[tuple[Rect, float, str]]:
    """(rect in points, backing scale, name) per screen, top-left origin.

    NSScreen.frame() is Cocoa space: origin bottom-left, Y up. AX and CGEvent
    use the primary screen's top-left with Y down, so Y is flipped here.
    """
    screens = AppKit.NSScreen.screens() or []
    if not screens:
        return []
    primary_height = float(screens[0].frame().size.height)
    out: list[tuple[Rect, float, str]] = []
    for screen in screens:
        f = screen.frame()
        out.append(
            (
                Rect(
                    round(f.origin.x),
                    round(primary_height - (f.origin.y + f.size.height)),
                    round(f.size.width),
                    round(f.size.height),
                ),
                float(screen.backingScaleFactor()),
                str(screen.localizedName() or ""),
            )
        )
    return out


def _ax_rect(element: Any) -> Rect | None:
    """AXPosition + AXSize → Rect in points (the space click() accepts)."""
    ok, pos = _ax_get(element, _AX_POSITION)
    if not ok or pos is None:
        return None
    ok, size = _ax_get(element, _AX_SIZE)
    if not ok or size is None:
        return None
    point, extent = _ax_point(pos), _ax_size(size)
    if point is None or extent is None:
        return None
    return Rect(round(point[0]), round(point[1]), round(extent[0]), round(extent[1]))


def _ax_role(element: Any) -> str:
    ok, role = _ax_get(element, _AX_ROLE)
    if not ok or not isinstance(role, str):
        return "unknown"
    mapped = _AX_ROLE_MAP.get(role)
    return mapped if mapped is not None else role.lower()


def _ax_name(element: Any, role: str | None = None) -> str:
    """Label of the element.

    AXValue is the content, not the name — except for static text, where the
    text *is* the label an agent filters on.
    """
    for attr in (_AX_TITLE, _AX_DESCRIPTION):
        ok, val = _ax_get(element, attr)
        if ok and isinstance(val, str) and val:
            return val
    ok, label = _ax_get(element, _AX_TITLE_UI_ELEMENT)
    if ok and label is not None:
        ok, val = _ax_get(label, _AX_VALUE)
        if ok and isinstance(val, str) and val:
            return val
    if (role if role is not None else _ax_role(element)) == "text":
        ok, val = _ax_get(element, _AX_VALUE)
        if ok and isinstance(val, str) and val:
            return val
    return ""


def _ax_identifier(element: Any) -> str:
    ok, val = _ax_get(element, _AX_IDENTIFIER)
    return val if ok and isinstance(val, str) else ""


def _ax_enabled(element: Any) -> bool:
    """Unsupported AXEnabled means "not disabled", not "disabled"."""
    ok, val = _ax_get(element, _AX_ENABLED)
    return True if not ok else bool(val)


def _ax_help(element: Any) -> str:
    ok, val = _ax_get(element, _AX_HELP)
    return val if ok and isinstance(val, str) else ""


def _ax_value(element: Any) -> str | None:
    ok, val = _ax_get(element, _AX_VALUE)
    if not ok or val is None:
        return None
    if isinstance(val, bool):  # before int: bool is an int subclass
        return "true" if val else "false"
    if isinstance(val, float) and val.is_integer():
        return str(int(val))  # NSNumber 1.0 -> "1", so checkbox states still map
    if isinstance(val, (int, float)):
        return str(val)
    return val if isinstance(val, str) else None


def _ax_states(element: Any, role: str, value: str | None = None) -> tuple[str, ...]:
    """Same vocabulary as the Windows provider (toggle/selection/expand only).

    No "focused" state: toggle verification compares whole state sets, so a
    focus change alone would read as a successful toggle.
    """
    states: list[str] = []
    ok, selected = _ax_get(element, _AX_SELECTED)
    if ok and selected:
        states.append("selected")
    ok, expanded = _ax_get(element, _AX_EXPANDED)
    if not ok and role == "treeitem":
        # Outline rows expose AXDisclosing, not AXExpanded.
        ok, expanded = _ax_get(element, _AX_DISCLOSING)
    if ok:
        states.append("expanded" if expanded else "collapsed")
    if role in ("checkbox", "radiobutton"):
        # Reuse the value the caller already read. AXValue is 0/1/2 (mixed);
        # report "unchecked" too, or a toggle that did nothing on an
        # unchecked box reads as "verification unavailable" instead of failed.
        if value is None:
            value = _ax_value(element)
        state = {
            "true": "checked",
            "1": "checked",
            "false": "unchecked",
            "0": "unchecked",
            "2": "indeterminate",
        }.get(value or "")
        if state is not None:
            states.append(state)
    return tuple(states)


def _ax_patterns(element: Any, role: str, actions: set[str]) -> tuple[str, ...]:
    patterns: list[str] = []
    if _AX_ACTION_PRESS in actions or role == "button":
        patterns.append("invoke")
    if role in ("edit", "combobox", "slider", "searchfield", "securetextfield"):
        patterns.append("value")
    if role in ("checkbox", "radiobutton"):
        patterns.append("toggle")
    if role in ("dataitem", "treeitem", "tabitem", "cell"):
        patterns.append("selection_item")
    if role in ("treeitem", "menuitem", "combobox"):
        patterns.append("expand_collapse")
    return tuple(patterns)


def _ax_identity(element: Any) -> tuple[str, str, str]:
    """(role, name, automation_id) — role read once and reused for the name."""
    role = _ax_role(element)
    return (role, _ax_name(element, role), _ax_identifier(element))


def _ax_runtime_id(element: Any) -> tuple[int, ...]:
    """CFHash of the underlying element: stable while the element lives.

    id() is not usable — every attribute read returns a fresh Python wrapper.
    """
    try:
        return (int(CoreFoundation.CFHash(element)),)
    except Exception:
        return ()


_UNSET: Any = object()


def _same_element(a: Any, b: Any) -> bool:
    """CFEqual: true when two AXUIElementRefs name the same UI element.

    Local comparison (pid + element id), no IPC. Unlike CFHash it does not
    collide, so it is the identity test for windows and focus.
    """
    if a is None or b is None:
        return False
    try:
        return bool(CoreFoundation.CFEqual(a, b))
    except Exception:
        return False


def _identity(role: str, name: str, aid: str) -> tuple[str, str, str]:
    return (role, name, aid)


def _to_element(
    element: Any,
    window_id: str,
    window_rect: Rect | None,
    parent_ref: str | None = None,
    *,
    rect: Rect | None = None,
) -> Element:
    role = _ax_role(element)
    if rect is None:
        rect = _ax_rect(element) or Rect(0, 0, 0, 0)
    name = _ax_name(element, role)
    aid = _ax_identifier(element)
    value = _ax_value(element)
    return Element(
        ref="",
        role=role,
        name=name,
        automation_id=aid,
        enabled=_ax_enabled(element),
        rect=rect,
        parent_ref=parent_ref,
        window_id=window_id,
        identity=_identity(role, name, aid),
        runtime_id=_ax_runtime_id(element),
        patterns=_ax_patterns(element, role, _ax_actions(element)),
        value=value,
        states=_ax_states(element, role, value),
        help_text=_ax_help(element),
        offscreen=_is_offscreen(rect, window_rect),
    )


def _is_offscreen(rect: Rect, window_rect: Rect | None) -> bool:
    """Offscreen = no overlap with the window. Zero-size containers are not offscreen."""
    if rect.width <= 0 or rect.height <= 0:
        return False
    if window_rect is None:
        return False
    return not (
        rect.left < window_rect.left + window_rect.width
        and window_rect.left < rect.left + rect.width
        and rect.top < window_rect.top + window_rect.height
        and window_rect.top < rect.top + rect.height
    )


def _walk_ax(
    root: Any,
    window_rect: Rect | None,
    max_depth: int,
    max_elements: int,
    include_offscreen: bool,
    truncated: list[bool],
    deadline: float,
) -> Iterator[tuple[Any, Any | None, Rect]]:
    """Yield (element, parent, rect); the rect is reused by the caller."""
    stack: list[tuple[Any, Any | None, int]] = [(root, None, 0)]
    count = 0
    while stack:
        node, parent, depth = stack.pop()
        if count >= max_elements or time.monotonic() > deadline:
            truncated[0] = True
            return
        rect = _ax_rect(node) or Rect(0, 0, 0, 0)
        if not include_offscreen and _is_offscreen(rect, window_rect):
            continue
        count += 1
        yield node, parent, rect
        children, complete = _ax_children_checked(node)
        if not complete:
            truncated[0] = True
        if depth >= max_depth:
            if children:
                truncated[0] = True
            continue
        budget = max_elements - count
        if len(children) > budget:
            truncated[0] = True
            children = children[:budget]
        for child in reversed(children):
            stack.append((child, node, depth + 1))


def _check_permission() -> None:
    try:
        trusted = bool(AX.AXIsProcessTrusted())
    except Exception:
        trusted = False
    if not trusted:
        raise ProviderUnavailableError(
            "macOS Accessibility permission not granted. Enable it in "
            "System Settings → Privacy & Security → Accessibility."
        )


def _process_name(pid: int) -> str:
    try:
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app and app.localizedName():
            return str(app.localizedName())
    except Exception:
        pass
    # NSRunningApplication is refreshed by the main run loop, which this
    # process never runs: an app launched later may be missing there.
    try:
        import psutil

        return str(psutil.Process(pid).name())
    except Exception:
        return ""


def _window_owner_pids() -> list[int] | None:
    """Pids owning normal (layer 0) windows, in z-order; None when unavailable.

    CGWindowList is queried fresh on every call, unlike
    NSWorkspace.runningApplications, which only updates on the main run loop
    (never run here) and misses apps launched after the first call. Owner
    pid and layer need no Screen Recording permission.
    """
    try:
        infos = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID,
        )
    except Exception:
        return None
    if infos is None:
        return None
    pids: list[int] = []
    for info in infos:
        try:
            if int(info.get(Quartz.kCGWindowLayer, -1)) != 0:
                continue
            pid = int(info[Quartz.kCGWindowOwnerPID])
        except Exception:
            continue
        if pid not in pids:
            pids.append(pid)
    return pids


def _ancestor_pids() -> list[int]:
    """This process and its ancestors, nearest first ([] when unknowable)."""
    pids: list[int] = []
    try:
        import psutil
    except Exception:
        return pids
    try:
        proc = psutil.Process(os.getpid())
        for _ in range(_ANCESTOR_LIMIT):
            if proc is None or proc.pid in pids:
                break
            pids.append(proc.pid)
            proc = proc.parent()
    except Exception:
        pass
    return pids


def _element_pid(element: Any) -> int:
    try:
        err, pid = AX.AXUIElementGetPid(element, None)
    except Exception:
        return 0
    return int(pid) if err == 0 else 0


def _cg_monitors() -> list[Monitor]:
    """Active displays from CoreGraphics: top-left origin, points, always current."""
    try:
        err, ids, count = Quartz.CGGetActiveDisplayList(32, None, None)
        if err != 0 or not ids:
            return []
        main = Quartz.CGMainDisplayID()
        out: list[Monitor] = []
        for display in list(ids)[: int(count)]:
            b = Quartz.CGDisplayBounds(display)
            rect = Rect(
                round(b.origin.x), round(b.origin.y), round(b.size.width), round(b.size.height)
            )
            out.append(Monitor(rect=rect, is_primary=display == main, name=f"Display {display}"))
        return out
    except Exception:
        return []


def _enum_monitors() -> list[Monitor]:
    monitors = _cg_monitors()
    if monitors:
        return monitors
    rects = _screen_rects()
    if not rects:
        return [Monitor(rect=Rect(0, 0, 0, 0), is_primary=True, name="Main")]
    return [
        Monitor(rect=rect, is_primary=rect.left == 0 and rect.top == 0, name=name)
        for rect, _scale, name in rects
    ]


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
    if method not in MOUSE_METHODS:
        raise ProviderError(f"unknown mouse method {method!r} (input|message)")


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
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
        if event is None:
            raise ProviderError("CGEventCreateKeyboardEvent returned None")
        Quartz.CGEventKeyboardSetUnicodeString(event, length, ch)
        Quartz.CGEventSetFlags(event, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


# Mac virtual key codes (kVK_*). Names follow core.keys.VK so a chord means the
# same key on both platforms: "delete"/"del" is FORWARD delete (VK_DELETE), and
# "backspace" is the key macOS labels "delete".
_MAC_KEY_CODES: dict[str, int] = {
    "return": 36,
    "enter": 36,
    "tab": 48,
    "space": 49,
    "backspace": 51,
    "delete": 117,
    "del": 117,
    "forwarddelete": 117,
    # No Insert key on Mac keyboards; kVK_Help sits in its place.
    "insert": 114,
    "ins": 114,
    "help": 114,
    "clear": 71,
    "esc": 53,
    "escape": 53,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
    "home": 115,
    "end": 119,
    "pageup": 116,
    "pgup": 116,
    "pagedown": 121,
    "pgdn": 121,
    "capslock": 57,
    # Physical keys by name, like VK_OEM_*: "plus" is the =/+ key.
    "plus": 24,
    "minus": 27,
    "comma": 43,
    "period": 47,
    # Keypad.
    "num0": 82,
    "num1": 83,
    "num2": 84,
    "num3": 85,
    "num4": 86,
    "num5": 87,
    "num6": 88,
    "num7": 89,
    "num8": 91,
    "num9": 92,
    "multiply": 67,
    "add": 69,
    "subtract": 78,
    "decimal": 65,
    "divide": 75,
    "volumeup": 72,
    "volumedown": 73,
    "volumemute": 74,
    "f1": 122,
    "f2": 120,
    "f3": 99,
    "f4": 118,
    "f5": 96,
    "f6": 97,
    "f7": 98,
    "f8": 100,
    "f9": 101,
    "f10": 109,
    "f11": 103,
    "f12": 111,
    "f13": 105,
    "f14": 107,
    "f15": 113,
    "f16": 106,
    "f17": 64,
    "f18": 79,
    "f19": 80,
    "f20": 90,
}

# Flags real keyboards set on these keys (kCGEventFlagMaskNumericPad /
# kCGEventFlagMaskSecondaryFn). Some text views ignore Shift+arrow selection
# without them; it is the macOS counterpart of Windows' EXTENDED_VKS.
_FLAG_NUMERIC_PAD = 1 << 21
_FLAG_SECONDARY_FN = 1 << 23
_KEY_EXTRA_FLAGS: dict[int, int] = {
    **{code: _FLAG_NUMERIC_PAD | _FLAG_SECONDARY_FN for code in (123, 124, 125, 126)},
    # forward delete, help, home, end, page up/down
    **{code: _FLAG_SECONDARY_FN for code in (117, 114, 115, 119, 116, 121)},
    # F1-F20
    **{
        code: _FLAG_SECONDARY_FN
        for code in (
            122,
            120,
            99,
            118,
            96,
            97,
            98,
            100,
            101,
            109,
            103,
            111,
            105,
            107,
            113,
            106,
            64,
            79,
            80,
            90,
        )
    },
    # keypad digits, operators, clear
    **{
        code: _FLAG_NUMERIC_PAD
        for code in (82, 83, 84, 85, 86, 87, 88, 89, 91, 92, 67, 69, 78, 65, 75, 71)
    },
}

# CGEventFlags masks (kCGEventFlagMask*). Not the Carbon shiftKey/cmdKey
# EventModifiers values, which CGEventSetFlags does not understand.
_FLAG_SHIFT = 1 << 17
_FLAG_CONTROL = 1 << 18
_FLAG_ALTERNATE = 1 << 19
_FLAG_COMMAND = 1 << 20

# Modifier name -> (key code, flag). "win" maps to Command, the key in its place.
_MODIFIERS: dict[str, tuple[int, int]] = {
    "shift": (56, _FLAG_SHIFT),
    "ctrl": (59, _FLAG_CONTROL),
    "control": (59, _FLAG_CONTROL),
    "alt": (58, _FLAG_ALTERNATE),
    "option": (58, _FLAG_ALTERNATE),
    "cmd": (55, _FLAG_COMMAND),
    "command": (55, _FLAG_COMMAND),
    "win": (55, _FLAG_COMMAND),
    "lwin": (55, _FLAG_COMMAND),
    "rwin": (54, _FLAG_COMMAND),
}

# US-layout key codes for single characters, so "cmd+s" presses the S key
# rather than typing "s" as text (which ignores the modifier).
_CHAR_KEY_CODES: dict[str, int] = {
    "a": 0,
    "s": 1,
    "d": 2,
    "f": 3,
    "h": 4,
    "g": 5,
    "z": 6,
    "x": 7,
    "c": 8,
    "v": 9,
    "b": 11,
    "q": 12,
    "w": 13,
    "e": 14,
    "r": 15,
    "y": 16,
    "t": 17,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "6": 22,
    "5": 23,
    "=": 24,
    "9": 25,
    "7": 26,
    "-": 27,
    "8": 28,
    "0": 29,
    "]": 30,
    "o": 31,
    "u": 32,
    "[": 33,
    "i": 34,
    "p": 35,
    "l": 37,
    "j": 38,
    "'": 39,
    "k": 40,
    ";": 41,
    "\\": 42,
    ",": 43,
    "/": 44,
    "n": 45,
    "m": 46,
    ".": 47,
    "`": 50,
}

# Shifted US-layout characters -> the unshifted key that produces them, so
# "ctrl++" or "@" work like on Windows (VkKeyScanW adds Shift there too).
_SHIFTED_CHARS: dict[str, str] = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
    "_": "-",
    "+": "=",
    "{": "[",
    "}": "]",
    "|": "\\",
    ":": ";",
    '"': "'",
    "<": ",",
    ">": ".",
    "?": "/",
    "~": "`",
}


def _chord_keys(parts: list[str]) -> tuple[list[str], list[int]]:
    """Split parsed chord parts into (modifier names, key codes).

    A shifted character adds Shift. A chord made only of modifiers
    (``"shift"``) presses those modifiers, as on Windows.
    """
    mods: list[str] = []
    codes: list[int] = []

    def add_mod(name: str) -> None:
        if all(_MODIFIERS[m][0] != _MODIFIERS[name][0] for m in mods):
            mods.append(name)

    for part in parts:
        if part in _MODIFIERS:
            add_mod(part)
            continue
        code = _MAC_KEY_CODES.get(part)
        if code is None:
            code = _CHAR_KEY_CODES.get(part)
        if code is None and part in _SHIFTED_CHARS:
            add_mod("shift")
            code = _CHAR_KEY_CODES[_SHIFTED_CHARS[part]]
        if code is None:
            raise ProviderError(f"Unknown key: {part!r}")
        codes.append(code)
    return mods, codes


# --- Provider ----------------------------------------------------------------


class MacOSProvider(DesktopProvider):
    """macOS Accessibility API provider (AX tree + CGEvent input)."""

    def __init__(self) -> None:
        _check_permission()
        self._system_wide = AX.AXUIElementCreateSystemWide()
        # Keep the OS default rather than refusing to start if this fails.
        with contextlib.suppress(Exception):
            AX.AXUIElementSetMessagingTimeout(self._system_wide, _AX_MESSAGING_TIMEOUT_S)
        # window_id → (ax_element, pid); _ids keys on (pid, AXWindowNumber).
        self._windows: dict[str, tuple[Any, int]] = {}
        self._ids: dict[tuple[int, int], str] = {}
        self._names: dict[str, str] = {}
        self._next_id = 1
        self._node_cache: OrderedDict[tuple[str, tuple[int, ...]], Any] = OrderedDict()

    @property
    def platform_name(self) -> str:
        return "macos"

    # --- Node cache ----------------------------------------------------------

    def _cache_node(self, node: Any, element: Element) -> None:
        if not element.runtime_id:
            return
        key = (element.window_id, element.runtime_id)
        self._node_cache[key] = node
        self._node_cache.move_to_end(key)
        while len(self._node_cache) > _NODE_CACHE_MAX:
            self._node_cache.popitem(last=False)

    def _node_alive(self, node: Any, element: Element) -> bool:
        if _ax_runtime_id(node) != element.runtime_id:
            return False
        if _ax_identity(node) != element.identity:
            return False
        rect = _ax_rect(node)
        return rect is not None and rect.width > 0 and rect.height > 0

    # --- Windows -------------------------------------------------------------

    def _register_window(self, ax_element: Any) -> str:
        pid = _element_pid(ax_element)
        # AXWindowNumber (the CGWindowID) is a fast key when the app exposes
        # it; it is not a documented attribute, so many apps don't.
        ok, number = _ax_get(ax_element, _AX_WINDOW_NUMBER)
        key: tuple[int, int] | None = None
        if ok and isinstance(number, int) and not isinstance(number, bool):
            key = (pid, int(number))
            wid = self._ids.get(key)
            if wid is not None and wid in self._windows:
                return wid
        # Otherwise CFEqual against the known windows of the same app. A
        # (pid, 0) fallback key would give every window of an app one id.
        for wid, (known, known_pid) in self._windows.items():
            if known_pid == pid and _same_element(known, ax_element):
                if key is not None:
                    self._ids[key] = wid
                return wid
        wid = f"w{self._next_id}"
        self._next_id += 1
        self._windows[wid] = (ax_element, pid)
        if key is not None:
            self._ids[key] = wid
        return wid

    def _forget(self, window_id: str) -> None:
        self._windows.pop(window_id, None)
        self._names.pop(window_id, None)
        for key in [k for k in self._ids if self._ids[k] == window_id]:
            del self._ids[key]
        for key in [k for k in self._node_cache if k[0] == window_id]:
            del self._node_cache[key]

    def _window_element(self, window_id: str) -> Any:
        try:
            ax_element, pid = self._windows[window_id]
        except KeyError:
            raise WindowNotFoundError(f"Unknown window_id: {window_id}") from None
        # A closed window answers kAXErrorInvalidUIElement; a quit app's pid is
        # gone. Drop the id only then: a busy app that misses the messaging
        # timeout must keep its window_id. Role, not rect: a minimized window
        # still has a rect but must stay usable.
        err, _role = _ax_read(ax_element, _AX_ROLE)
        if err == 0:
            return ax_element
        if err == _AX_ERROR_API_DISABLED:
            _check_permission()  # revoked mid-session: say so, not "closed"
            raise ProviderUnavailableError("macOS Accessibility API is disabled")
        if err == _AX_ERROR_INVALID_ELEMENT or not _pid_alive(pid):
            self._forget(window_id)
            raise WindowNotFoundError(f"Window {window_id} was closed")
        raise ProviderError(f"Window {window_id} is not responding ({_ax_error(err)}); try again")

    def _active_window_element(self) -> Any | None:
        """The focused window of the frontmost app: what receives input now."""
        ok, app = _ax_get(self._system_wide, _AX_FOCUSED_APP)
        if not ok or app is None:
            return None
        ok, win = _ax_get(app, _AX_FOCUSED_WINDOW)
        if not ok or win is None:
            return None
        # A focused sheet belongs to its window, which is what callers hold.
        for _ in range(_ANCESTOR_LIMIT):
            ok, role = _ax_get(win, _AX_ROLE)
            if not ok or role != "AXSheet":
                break
            ok, parent = _ax_get(win, _AX_PARENT)
            if not ok or parent is None:
                break
            win = parent
        return win

    def _window_info(self, ax_element: Any, active: Any = _UNSET) -> WindowInfo | None:
        """*active*: the active window element when the caller already read it."""
        rect = _ax_rect(ax_element)
        if rect is None or rect.width <= 0:
            return None
        window_id = self._register_window(ax_element)
        pid = self._windows[window_id][1]
        process_name = self._names.get(window_id)
        if process_name is None:
            process_name = _process_name(pid)
            if process_name:
                self._names[window_id] = process_name
        # Not the window's AXFocused: that is "key window of its own app" and
        # stays true for background apps, so several windows would be "active"
        # and activate() would report success while another app is in front.
        if active is _UNSET:
            active = self._active_window_element()
        return WindowInfo(
            window_id=window_id,
            title=_ax_name(ax_element),
            process_name=process_name,
            rect=rect,
            is_active=_same_element(active, ax_element),
            is_visible=True,
        )

    def _app_pids(self) -> list[int]:
        pids = _window_owner_pids()
        if pids is not None:
            return pids
        # Fallback: may miss apps launched after the first call (no run loop).
        return [
            int(app.processIdentifier())
            for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications() or []
            if app.activationPolicy() == AppKit.NSApplicationActivationPolicyRegular
        ]

    def list_windows(self) -> list[WindowInfo]:
        result: list[WindowInfo] = []
        active = self._active_window_element()
        for pid in self._app_pids():
            try:
                app_element = AX.AXUIElementCreateApplication(pid)
                ok, windows = _ax_get(app_element, _AX_WINDOWS)
                if not ok or not windows:
                    continue
                for win in windows:
                    info = self._window_info(win, active)
                    if info is not None:
                        result.append(info)
            except Exception:
                continue
        if not result:
            # Every read fails silently once Accessibility permission is
            # revoked; report that instead of "no windows".
            _check_permission()
        return result

    def get_active_window(self) -> WindowInfo | None:
        win = self._active_window_element()
        if win is None:
            return None
        return self._window_info(win, win)

    def get_window_info(self, window_id: str) -> WindowInfo:
        info = self._window_info(self._window_element(window_id))
        if info is None:
            raise WindowNotFoundError(f"Window {window_id} not found or hidden")
        return info

    def activate_window(self, window_id: str) -> None:
        """Best effort; ``Window.activate`` verifies the result via ``is_active``."""
        ax_element = self._window_element(window_id)
        pid = self._windows[window_id][1]
        with contextlib.suppress(Exception):
            ok, minimized = _ax_get(ax_element, _AX_MINIMIZED)
            if ok and minimized:
                AX.AXUIElementSetAttributeValue(ax_element, _AX_MINIMIZED, False)
        with contextlib.suppress(Exception):
            if _AX_ACTION_RAISE in _ax_actions(ax_element):
                AX.AXUIElementPerformAction(ax_element, _AX_ACTION_RAISE)
            AX.AXUIElementSetAttributeValue(ax_element, _AX_MAIN, True)
        # AXFrontmost through accessibility works for any pid. NSRunningApplication
        # may not know apps launched after the first call (no run loop here), and
        # its IgnoringOtherApps option is ignored from macOS 14 on.
        with contextlib.suppress(Exception):
            app_element = AX.AXUIElementCreateApplication(pid)
            if AX.AXUIElementSetAttributeValue(app_element, _AX_FRONTMOST, True) == 0:
                return
        with contextlib.suppress(Exception):
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app:
                app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)

    # --- Tree capture --------------------------------------------------------

    def capture_tree(
        self,
        window_id: str,
        *,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> TreeCapture:
        root = self._window_element(window_id)
        window_rect = _ax_rect(root)
        elements: list[Element] = []
        by_node: dict[int, Element] = {}
        truncated = [False]
        deadline = time.monotonic() + _TREE_TIMEOUT_S
        for node, parent, rect in _walk_ax(
            root, window_rect, max_depth, max_elements, include_offscreen, truncated, deadline
        ):
            el = _to_element(node, window_id, window_rect, rect=rect)
            elements.append(el)
            by_node[id(node)] = el
            self._cache_node(node, el)
            if parent is not None:
                parent_el = by_node.get(id(parent))
                if parent_el is not None:
                    el._parent = parent_el
        return TreeCapture(elements=elements, truncated=truncated[0])

    # --- Re-location ---------------------------------------------------------

    def _locate(self, root: Any, element: Element, *, for_action: bool = False) -> Any:
        if element.runtime_id:
            key = (element.window_id, element.runtime_id)
            node = self._node_cache.get(key)
            if (
                node is not None
                and self._node_alive(node, element)
                and (not for_action or self._under_root(node, root))
            ):
                self._node_cache.move_to_end(key)
                return node
            self._node_cache.pop(key, None)
        node = self._locate_walk(root, element)
        self._cache_node(node, element)
        return node

    def _under_root(self, node: Any, root: Any) -> bool:
        """True when *node* is still inside *root*'s subtree (CFEqual, no hash collisions)."""
        current = node
        for _ in range(_LOCATE_MAX_DEPTH):
            if _same_element(current, root):
                return True
            ok, parent = _ax_get(current, _AX_PARENT)
            if not ok or parent is None:
                return False
            current = parent
        return False

    def _locate_walk(self, root: Any, element: Element) -> Any:
        want_rid = element.runtime_id
        matches: list[Any] = []
        stack: list[tuple[Any, int]] = [(root, 0)]
        visited = 0
        hit_cap = False
        deadline = time.monotonic() + _LOCATE_TIMEOUT_S
        # With a RuntimeId, keep scanning past the second identical control:
        # the original may come later, and stopping early would report it
        # as ambiguous. This walk is the only search path (no FindAll on AX).
        while stack and (want_rid or len(matches) < 2):
            node, depth = stack.pop()
            visited += 1
            if visited > _LOCATE_MAX_ELEMENTS or time.monotonic() > deadline:
                hit_cap = True
                break
            try:
                # Role first: one read rejects most nodes before the name
                # lookup (title, description, label, value) runs.
                if _ax_role(node) == element.identity[0] and _ax_identity(node) == element.identity:
                    matches.append(node)
                    if want_rid and _ax_runtime_id(node) == want_rid:
                        return node
            except Exception:
                pass
            if depth >= _LOCATE_MAX_DEPTH:
                continue
            children, complete = _ax_children_checked(node)
            if not complete:
                hit_cap = True  # an unreadable subtree: absence is not proven
            for child in reversed(children):
                stack.append((child, depth + 1))
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise AmbiguousElementError(
                f"{len(matches)}+ live elements match {element.role}/{element.name!r} "
                f"(aid={element.automation_id!r}) and none carries the original "
                "identity; refusing to guess which one was meant"
            )
        if hit_cap:
            raise SearchCapError(
                f"Element {element.role}/{element.name!r} not found within the search cap "
                f"({_LOCATE_MAX_ELEMENTS} nodes / {_LOCATE_TIMEOUT_S:.0f}s); "
                "it may exist deeper in the tree"
            )
        raise ElementNotFoundError(f"Element {element.role}/{element.name!r} no longer in tree")

    def read_element(self, element: Element) -> Element:
        root = self._window_element(element.window_id)
        node = self._locate(root, element)
        return _to_element(node, element.window_id, _ax_rect(root), element.parent_ref)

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
        root = self._window_element(window_id)
        window_rect = _ax_rect(root)
        out: list[Element] = []
        stack: list[Any] = [root]
        visited = 0
        hit_cap = False
        deadline = time.monotonic() + _LOCATE_TIMEOUT_S
        while stack and len(out) < max_results:
            if visited > _LOCATE_MAX_ELEMENTS or time.monotonic() > deadline:
                hit_cap = True
                break
            visited += 1
            node = stack.pop()
            try:
                if (
                    (role is None or _ax_role(node) == role)
                    and (name is None or _ax_name(node, role) == name)
                    and (automation_id is None or _ax_identifier(node) == automation_id)
                ):
                    el = _to_element(node, window_id, window_rect)
                    # Same filter as the Windows provider: no zero-size elements
                    # unless offscreen ones were asked for.
                    visible = not el.offscreen and el.rect.width > 0 and el.rect.height > 0
                    if include_offscreen or visible:
                        out.append(el)
                        # Acting on a found element is the common next step;
                        # without the cached node it costs a full walk.
                        self._cache_node(node, el)
            except Exception:
                pass
            children, complete = _ax_children_checked(node)
            hit_cap = hit_cap or not complete
            stack.extend(reversed(children))
        if hit_cap:
            # Unlike UIA FindAll this search is bounded, and the interface has
            # no truncation flag: an empty result would read as "none", and a
            # single match as "unique" while a second may exist deeper.
            raise SearchCapError(
                f"Search for role={role!r} name={name!r} automation_id={automation_id!r} "
                f"hit its cap ({_LOCATE_MAX_ELEMENTS} nodes / {_LOCATE_TIMEOUT_S:.0f}s, "
                f"{len(out)} found so far); narrow it (role + name, or parent_ref)"
            )
        return out

    # --- Element actions -----------------------------------------------------

    def click_element(self, element: Element) -> None:
        root = self._window_element(element.window_id)
        node = self._locate(root, element, for_action=True)
        if _AX_ACTION_PRESS in _ax_actions(node):
            # Once issued, never fall back to a coordinate click.
            _ax_perform(node, _AX_ACTION_PRESS, element)
            return
        rect = _ax_rect(node) or element.rect
        window_rect = _ax_rect(root)
        point = rect.center
        if window_rect is not None and not (
            window_rect.left <= point.x < window_rect.left + window_rect.width
            and window_rect.top <= point.y < window_rect.top + window_rect.height
        ):
            raise ProviderError(
                f"{element.role}/{element.name!r} is outside window {element.window_id}; "
                "activate_window first"
            )
        # Real input hits whatever is on top: refuse unless the point belongs to
        # the target itself. Checking only "same window" is not enough: rows
        # scrolled out of a list keep frames inside the window, over toolbars.
        covered = self._point_covered(point, node, root)
        if covered:
            raise ProviderError(
                f"({point.x}, {point.y}) is {covered}; activate_window"
                f"({element.window_id!r}) or scroll_into_view first"
            )
        self.click(point.x, point.y)

    def _point_covered(self, point: Point, node: Any, root: Any) -> str:
        """Why a click at *point* would miss *node* ("" = it would hit it).

        Hit-tests the point and walks up from the hit element: it must be
        *node* or inside it. A dialog of the same app on top counts as the
        target too (its owner is busy with it, like a Windows owned dialog).
        """
        try:
            err, hit = AX.AXUIElementCopyElementAtPosition(
                self._system_wide, float(point.x), float(point.y), None
            )
        except Exception:
            return ""
        if err != 0 or hit is None:
            return ""  # hit-testing unsupported here: the rect check stands
        if _element_pid(hit) != _element_pid(root):
            return "covered by another app's window"
        ok, hit_window = _ax_get(hit, _AX_WINDOW)
        if ok and hit_window is not None and not _same_element(hit_window, root):
            ok, subrole = _ax_get(hit_window, _AX_SUBROLE)
            if ok and subrole in _AX_DIALOG_SUBROLES:
                return ""
            return "covered by another window"
        current = hit
        for _ in range(_LOCATE_MAX_DEPTH):
            if _same_element(current, node):
                return ""  # the target or something inside it
            if _same_element(current, root):
                break
            ok, parent = _ax_get(current, _AX_PARENT)
            if not ok or parent is None:
                break
            current = parent
        # Hit-testing often stops at the enclosing row/cell for static text:
        # a hit on an ancestor of the target is fine, unless it is the window
        # itself (the point is then on chrome such as the title bar).
        if not _same_element(hit, root):
            current = node
            for _ in range(_LOCATE_MAX_DEPTH):
                ok, parent = _ax_get(current, _AX_PARENT)
                if not ok or parent is None or _same_element(parent, root):
                    break
                if _same_element(parent, hit):
                    return ""
                current = parent
        return "on another control (the target may be scrolled out of view)"

    def set_value(self, element: Element, value: str) -> None:
        root = self._window_element(element.window_id)
        node = self._locate(root, element, for_action=True)
        _ax_set(node, _AX_VALUE, value, element, "Setting AXValue")

    def get_value(self, element: Element) -> str:
        root = self._window_element(element.window_id)
        value = _ax_value(self._locate(root, element))
        if value is None:
            # Like Windows without ValuePattern: "" would make verify value=""
            # pass on buttons and groups.
            raise ProviderError(f"Element {element.name!r} has no AXValue")
        return value

    def _perform(self, element: Element, action: str, node: Any | None = None) -> None:
        if node is None:
            node = self._locate(self._window_element(element.window_id), element, for_action=True)
        _ax_perform(node, action, element)

    def toggle(self, element: Element) -> None:
        node = self._locate(self._window_element(element.window_id), element, for_action=True)
        # Windows raises without TogglePattern; pressing a plain button here
        # would invoke it instead.
        if "toggle" not in _ax_patterns(node, _ax_role(node), set()):
            raise ProviderError(f"Element {element.name!r} cannot be toggled")
        self._perform(element, _AX_ACTION_PRESS, node)

    def select(self, element: Element) -> None:
        node = self._locate(self._window_element(element.window_id), element, for_action=True)
        # Tabs and radio buttons select on AXPress; table/outline rows and
        # cells usually have no AXPress and select through AXSelected.
        if _AX_ACTION_PRESS in _ax_actions(node):
            self._perform(element, _AX_ACTION_PRESS, node)
            return
        _ax_set(node, _AX_SELECTED, True, element, "Selecting")

    def expand(self, element: Element) -> None:
        root = self._window_element(element.window_id)
        node = self._locate(root, element, for_action=True)
        if _AX_ACTION_EXPAND in _ax_actions(node):
            self._perform(element, _AX_ACTION_EXPAND, node)
            return
        _ax_set(node, _expand_attr(node), True, element, "Expanding")

    def collapse(self, element: Element) -> None:
        root = self._window_element(element.window_id)
        node = self._locate(root, element, for_action=True)
        if _AX_ACTION_COLLAPSE in _ax_actions(node):
            self._perform(element, _AX_ACTION_COLLAPSE, node)
            return
        _ax_set(node, _expand_attr(node), False, element, "Collapsing")

    def scroll_into_view(self, element: Element) -> None:
        root = self._window_element(element.window_id)
        node = self._locate(root, element, for_action=True)
        if _AX_ACTION_SCROLL_TO_VISIBLE not in _ax_actions(node):
            raise ProviderError(
                f"{element.role}/{element.name!r} does not support AXScrollToVisible; "
                "scroll its container with action='scroll'"
            )
        _ax_perform(node, _AX_ACTION_SCROLL_TO_VISIBLE, element)

    def get_children(self, element: Element, limit: int | None = None) -> list[Element]:
        root = self._window_element(element.window_id)
        window_rect = _ax_rect(root)
        node = self._locate(root, element)
        children = _ax_children(node)
        if limit is not None:
            children = children[:limit]
        out: list[Element] = []
        for child in children:
            el = _to_element(child, element.window_id, window_rect, element.ref)
            self._cache_node(child, el)
            out.append(el)
        return out

    # --- Focus ---------------------------------------------------------------

    def _focused_element(self) -> Any | None:
        ok, app = _ax_get(self._system_wide, _AX_FOCUSED_APP)
        if not ok or app is None:
            return None
        ok, focused = _ax_get(app, _AX_FOCUSED_ELEMENT)
        return focused if ok and focused is not None else None

    def focused_control(self) -> dict[str, Any] | None:
        try:
            focused = self._focused_element()
            if focused is None:
                return None
            role = _ax_role(focused)
            info: dict[str, Any] = {
                "role": role,
                "name": _ax_name(focused, role),
                "automation_id": _ax_identifier(focused),
            }
            # Value only where Windows has a ValuePattern; a checkbox's 0/1
            # would otherwise feed type_text's readback.
            if "value" in _ax_patterns(focused, role, set()):
                value = _ax_value(focused)
                if value is not None:
                    info["value"] = value
            return info
        except Exception:
            return None

    def focus_contains(self, element: Element) -> bool | None:
        try:
            focused = self._focused_element()
            if focused is None:
                return None
            # The live node the ref was resolved to, when cached: CFEqual
            # cannot collide the way the CFHash RuntimeId can.
            target = (
                self._node_cache.get((element.window_id, element.runtime_id))
                if element.runtime_id
                else None
            )

            def is_target(n: Any) -> bool:
                if target is not None:
                    return _same_element(n, target)
                return bool(element.runtime_id) and _ax_runtime_id(n) == element.runtime_id

            # Identity alone is not proof: every unnamed text field shares
            # ("edit", "", ""). Accept it only when there is no RuntimeId.
            if _ax_identity(focused) == element.identity and (
                not element.runtime_id or is_target(focused)
            ):
                return True
            if not element.runtime_id:
                return None
            if is_target(focused):
                return True
            current = focused
            for _ in range(_FOCUS_WALK_MAX):
                ok, parent = _ax_get(current, _AX_PARENT)
                if not ok or parent is None:
                    return None
                if is_target(parent):
                    return True
                ok, raw_role = _ax_get(parent, _AX_ROLE)
                if ok and raw_role == "AXWindow":
                    return False
                current = parent
            return None
        except Exception:
            return None

    # --- Monitors / placement ------------------------------------------------

    def list_monitors(self) -> list[Monitor]:
        return _enum_monitors()

    def move_window(self, window_id: str, rect: Rect, *, maximize: bool | None = None) -> None:
        ax_element = self._window_element(window_id)
        # move_to_free_monitor catches ProviderError only: a raw bridge
        # exception would break activation instead of reporting moved=false.
        try:
            point = AX.AXValueCreate(
                AX.kAXValueCGPointType, Quartz.CGPointMake(rect.left, rect.top)
            )
            size = AX.AXValueCreate(
                AX.kAXValueCGSizeType, Quartz.CGSizeMake(rect.width, rect.height)
            )
            if point is None or size is None:
                raise ProviderError(f"Cannot build AXValue for window {window_id}")
            err = AX.AXUIElementSetAttributeValue(ax_element, _AX_POSITION, point)
            if err != 0:
                raise ProviderError(f"Cannot move window {window_id}: {_ax_error(err)}")
            err = AX.AXUIElementSetAttributeValue(ax_element, _AX_SIZE, size)
            if err != 0:
                raise ProviderError(f"Cannot resize window {window_id}: {_ax_error(err)}")
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                f"Cannot move window {window_id}: {type(exc).__name__}: {exc}"
            ) from exc

    def restored_rect(self, window_id: str) -> Rect:
        rect = _ax_rect(self._window_element(window_id))
        if rect is None:
            raise ProviderError(f"Cannot read rect of window {window_id}")
        return rect

    def terminal_window_id(self) -> str | None:
        """The window of the terminal/IDE hosting this process, or None.

        The MCP server is spawned by the client, which is spawned by the
        terminal, so the terminal is an ancestor — not this process. Walk the
        ancestry and take the first app that has a window.
        """
        for pid in _ancestor_pids():
            try:
                app_element = AX.AXUIElementCreateApplication(pid)
                ok, windows = _ax_get(app_element, _AX_WINDOWS)
                if not ok or not windows:
                    continue
                # The window the user typed the command into is the app's
                # focused one; the first listed is only a fallback.
                ok, focused = _ax_get(app_element, _AX_FOCUSED_WINDOW)
                candidates = ([focused] if ok and focused is not None else []) + list(windows)
                for win in candidates:
                    info = self._window_info(win)
                    if info is not None:
                        return info.window_id
            except Exception:
                continue
        return None

    # --- Vision --------------------------------------------------------------

    def screenshot(
        self,
        region: Rect | None = None,
        *,
        max_width: int = 0,
        image_format: str = "png",
        quality: int = 85,
    ) -> Screenshot:
        import mss

        fmt = image_format.lower()
        if fmt == "jpg":
            fmt = "jpeg"
        if fmt not in ("png", "jpeg"):
            raise ProviderError(f"unsupported image_format: {image_format!r} (png|jpeg)")
        if not 1 <= quality <= 100:
            raise ProviderError(f"quality must be 1-100, got {quality}")
        if max_width < 0:
            raise ProviderError(f"max_width must be >= 0, got {max_width}")

        with mss.MSS() as sct:
            if region is None:
                mon = sct.monitors[0]
                shot = sct.grab(mon)
                # The rect of what was grabbed, not a separate NSScreen query
                # that could disagree with it (and goes stale without a run loop).
                rect = Rect(mon["left"], mon["top"], mon["width"], mon["height"])
            else:
                shot = sct.grab(region.__dict__)
                rect = region
            img = Image.frombuffer("RGB", shot.size, shot.bgra, "raw", "BGRX", 0, 1)
        # mss grabs physical pixels; rect is in points. scale is image/rect.
        scale = img.width / rect.width if rect.width else 1.0
        if max_width and img.width > max_width:
            height = max(1, round(img.height * max_width / img.width))
            img = img.resize((max_width, height), Image.Resampling.LANCZOS)
            scale = max_width / rect.width if rect.width else 1.0
        buf = io.BytesIO()
        if fmt == "png":
            img.save(buf, "PNG", compress_level=1)
            mime = "image/png"
        else:
            img.save(buf, "JPEG", quality=quality)
            mime = "image/jpeg"
        return Screenshot(png_bytes=buf.getvalue(), rect=rect, mime_type=mime, scale=scale)

    # --- Input ---------------------------------------------------------------

    def click(self, x: int, y: int, *, button: str = "left", method: str = "input") -> None:
        _check_method(method)
        p = Point(x, y)
        cg_button, down, up, _dragged = _mouse_events(button)
        _post_mouse(p, Quartz.kCGEventMouseMoved, cg_button)
        _post_mouse(p, down, cg_button, click_state=1)
        _post_mouse(p, up, cg_button, click_state=1)

    def double_click(self, x: int, y: int, *, method: str = "input") -> None:
        _check_method(method)
        p = Point(x, y)
        _post_mouse(p, Quartz.kCGEventMouseMoved, Quartz.kCGMouseButtonLeft)
        # clickState=2 is what makes AppKit report a double-click.
        for state in (1, 2):
            _post_mouse(p, Quartz.kCGEventLeftMouseDown, Quartz.kCGMouseButtonLeft, state)
            _post_mouse(p, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft, state)

    def right_click(self, x: int, y: int, *, method: str = "input") -> None:
        self.click(x, y, button="right", method=method)

    def hotkey(self, *keys: str) -> None:
        if not keys:
            raise ProviderError("hotkey() requires at least one key")
        self.press_key("+".join(keys))

    def drag(
        self, start: Point, end: Point, *, button: str = "left", method: str = "input"
    ) -> None:
        _check_method(method)
        cg_button, down, up, dragged = _mouse_events(button)
        _post_mouse(start, Quartz.kCGEventMouseMoved, cg_button)
        _post_mouse(start, down, cg_button, click_state=1)
        time.sleep(0.05)
        steps = min(max(abs(end.x - start.x), abs(end.y - start.y)), _DRAG_MAX_STEPS)
        try:
            for i in range(1, steps):
                _post_mouse(
                    Point(
                        start.x + (end.x - start.x) * i // steps,
                        start.y + (end.y - start.y) * i // steps,
                    ),
                    dragged,
                    cg_button,
                )
                time.sleep(0.01)
        except Exception:
            _post_mouse(end, up, cg_button)
            raise
        _post_mouse(end, dragged, cg_button)
        _post_mouse(end, up, cg_button)

    def type_text(self, text: str) -> str:
        from python_computer_use.core.desktop import settled_last_line, strip_auto_list_marker

        lines = _normalize_newlines(text).split("\n")
        typed: list[str] = []
        lagging = False
        for index, line in enumerate(lines):
            if index:
                _post_key(_MAC_KEY_CODES["enter"], True)
                _post_key(_MAC_KEY_CODES["enter"], False)
                time.sleep(_TYPE_LINE_DELAY_S)
                if line.lstrip().startswith(("-", "*", "+")) or re.match(
                    r"\d{1,3}[.)]\s", line.lstrip()
                ):
                    current = settled_last_line(
                        self.focused_control, typed[-1], retries=0 if lagging else 4
                    )
                    lagging = lagging or (current or "").rstrip() == typed[-1].rstrip()
                    if current is not None:
                        line = strip_auto_list_marker(line, current)
            typed.append(line)
            for ch in line:
                if ch == "\t":
                    _post_key(_MAC_KEY_CODES["tab"], True)
                    _post_key(_MAC_KEY_CODES["tab"], False)
                elif ch != "\r":
                    _post_text(ch)
        return "\n".join(typed)

    def press_key(self, key: str) -> None:
        from python_computer_use.core.keys import parse_chord

        try:
            parts = parse_chord(key)
        except ValueError as exc:
            raise ProviderError(str(exc)) from None
        mods, codes = _chord_keys(parts)
        # Post the modifier keydowns too (some apps ignore flags alone); each
        # event carries the flags of the modifiers held at that moment.
        held = 0
        pressed: list[tuple[int, int]] = []
        try:
            for name in mods:
                code, flag = _MODIFIERS[name]
                held |= flag
                _post_key(code, True, held)
                pressed.append((code, flag))
            for code in codes:
                extra = _KEY_EXTRA_FLAGS.get(code, 0)
                _post_key(code, True, held | extra)
                _post_key(code, False, held | extra)
        finally:
            for code, flag in reversed(pressed):
                held &= ~flag
                _post_key(code, False, held)

    def scroll(self, x: int, y: int, *, dx: int = 0, dy: int = 0, method: str = "input") -> None:
        _check_method(method)
        _post_mouse(Point(x, y), Quartz.kCGEventMouseMoved, Quartz.kCGMouseButtonLeft)
        if dy:
            event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, dy)
            if event:
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        if dx:
            # wheelCount=2: (vertical, horizontal). CGEvent's horizontal axis
            # is positive = left; the API (like Windows HWHEEL) is positive = right.
            event = Quartz.CGEventCreateScrollWheelEvent(
                None, Quartz.kCGScrollEventUnitLine, 2, 0, -dx
            )
            if event:
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def to_dict(self) -> dict[str, Any]:
        return {"platform": self.platform_name}
