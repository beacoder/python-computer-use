"""Accessibility (AX) and CoreGraphics reads: attributes, element state, walks, displays."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

from python_computer_use.core.types import Element, Monitor, Rect
from python_computer_use.providers._common import identity, process_name
from python_computer_use.providers.base import (
    OutcomeUnknownError,
    ProviderError,
    ProviderUnavailableError,
)
from python_computer_use.providers.macos._frameworks import AX, AppKit, CoreFoundation, Quartz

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
        identity=identity(role, name, aid),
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
    return process_name(pid)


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
