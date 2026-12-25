"""``MacOSProvider``: the Accessibility API for the tree, CGEvent for input."""

from __future__ import annotations

import contextlib
import functools
import time
from collections.abc import Callable
from typing import Any

from python_computer_use.core.keys import parse_chord
from python_computer_use.core.types import (
    Element,
    Monitor,
    Point,
    Rect,
    Screenshot,
    TreeCapture,
    WindowInfo,
)
from python_computer_use.providers._common import (
    ANCESTOR_LIMIT,
    LOCATE_TIMEOUT_S,
    TREE_TIMEOUT_S,
    SharedProvider,
    ancestor_pids,
    capture_screenshot,
    drag_points,
    input_already_sent,
    locate_result,
    send_in_order,
    type_lines,
)
from python_computer_use.providers.base import (
    ProviderError,
    ProviderUnavailableError,
    SearchCapError,
    WindowNotFoundError,
)
from python_computer_use.providers.macos._ax import (
    _AX_ACTION_COLLAPSE,
    _AX_ACTION_EXPAND,
    _AX_ACTION_PRESS,
    _AX_ACTION_RAISE,
    _AX_ACTION_SCROLL_TO_VISIBLE,
    _AX_DIALOG_SUBROLES,
    _AX_ERROR_API_DISABLED,
    _AX_ERROR_INVALID_ELEMENT,
    _AX_FOCUSED_APP,
    _AX_FOCUSED_ELEMENT,
    _AX_FOCUSED_WINDOW,
    _AX_FRONTMOST,
    _AX_MAIN,
    _AX_MINIMIZED,
    _AX_PARENT,
    _AX_POSITION,
    _AX_ROLE,
    _AX_SELECTED,
    _AX_SIZE,
    _AX_SUBROLE,
    _AX_VALUE,
    _AX_WINDOW,
    _AX_WINDOW_NUMBER,
    _AX_WINDOWS,
    _ax_actions,
    _ax_children,
    _ax_children_checked,
    _ax_error,
    _ax_get,
    _ax_identifier,
    _ax_identity,
    _ax_name,
    _ax_patterns,
    _ax_perform,
    _ax_read,
    _ax_rect,
    _ax_role,
    _ax_runtime_id,
    _ax_set,
    _ax_value,
    _check_permission,
    _element_pid,
    _enum_monitors,
    _expand_attr,
    _pid_alive,
    _process_name,
    _same_element,
    _to_element,
    _walk_ax,
    _window_owner_pids,
)
from python_computer_use.providers.macos._events import (
    _check_method,
    _mouse_events,
    _post_key,
    _post_mouse,
    _post_text,
)
from python_computer_use.providers.macos._frameworks import AX, AppKit, Quartz
from python_computer_use.providers.macos._keys import (
    _KEY_EXTRA_FLAGS,
    _MAC_KEY_CODES,
    _MODIFIERS,
    _chord_keys,
)

_LOCATE_MAX_ELEMENTS = 3000
_LOCATE_MAX_DEPTH = 100
_FOCUS_WALK_MAX = 64
# Per-message AX timeout. The default (~6s) lets one hung app stall every
# list_windows/tree call; set on the system-wide element it applies to all.
_AX_MESSAGING_TIMEOUT_S = 1.0
_UNSET: Any = object()


class MacOSProvider(SharedProvider):
    """macOS Accessibility API provider (AX tree + CGEvent input)."""

    def __init__(self) -> None:
        super().__init__()
        _check_permission()
        self._system_wide = AX.AXUIElementCreateSystemWide()
        # Keep the OS default rather than refusing to start if this fails.
        with contextlib.suppress(Exception):
            AX.AXUIElementSetMessagingTimeout(self._system_wide, _AX_MESSAGING_TIMEOUT_S)
        # window_id → (ax_element, pid); _ids keys on (pid, AXWindowNumber).
        self._windows: dict[str, tuple[Any, int]] = {}
        self._ids: dict[tuple[int, int], str] = {}
        self._next_id = 1

    @property
    def platform_name(self) -> str:
        return "macos"

    # --- Node cache ----------------------------------------------------------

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
        for key in [k for k in self._ids if self._ids[k] == window_id]:
            del self._ids[key]
        self._drop_window(window_id)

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
        for _ in range(ANCESTOR_LIMIT):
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
        name = self._process_name_for(window_id, pid, _process_name)
        # Not the window's AXFocused: that is "key window of its own app" and
        # stays true for background apps, so several windows would be "active"
        # and activate() would report success while another app is in front.
        if active is _UNSET:
            active = self._active_window_element()
        return WindowInfo(
            window_id=window_id,
            title=_ax_name(ax_element),
            process_name=name,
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
        truncated = [False]
        deadline = time.monotonic() + TREE_TIMEOUT_S
        elements = self._collect_tree(
            (node, parent, _to_element(node, window_id, window_rect, rect=rect))
            for node, parent, rect in _walk_ax(
                root, window_rect, max_depth, max_elements, include_offscreen, truncated, deadline
            )
        )
        return TreeCapture(elements=elements, truncated=truncated[0])

    # --- Re-location ---------------------------------------------------------

    def _locate_uncached(self, root: Any, element: Element) -> Any:
        # No in-app FindAll on AX: the walk is the only search.
        return self._locate_walk(root, element)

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
        deadline = time.monotonic() + LOCATE_TIMEOUT_S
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
        return locate_result(
            matches, hit_cap, element, max_elements=_LOCATE_MAX_ELEMENTS, original="identity"
        )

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
        deadline = time.monotonic() + LOCATE_TIMEOUT_S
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
                f"hit its cap ({_LOCATE_MAX_ELEMENTS} nodes / {LOCATE_TIMEOUT_S:.0f}s, "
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
        for pid in ancestor_pids():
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
        # Rects are points; Retina images are pixels: the ratio comes from the image.
        return capture_screenshot(
            region,
            max_width=max_width,
            image_format=image_format,
            quality=quality,
            scale_from_image=True,
        )

    # --- Input ---------------------------------------------------------------

    def click(self, x: int, y: int, *, button: str = "left", method: str = "input") -> None:
        _check_method(method)
        p = Point(x, y)
        cg_button, down, up, _dragged = _mouse_events(button)
        _post_mouse(p, Quartz.kCGEventMouseMoved, cg_button)
        _post_mouse(p, down, cg_button, click_state=1)
        with input_already_sent():
            _post_mouse(p, up, cg_button, click_state=1)

    def double_click(self, x: int, y: int, *, method: str = "input") -> None:
        _check_method(method)
        p = Point(x, y)
        _post_mouse(p, Quartz.kCGEventMouseMoved, Quartz.kCGMouseButtonLeft)
        # clickState=2 is what makes AppKit report a double-click.
        send_in_order(
            functools.partial(_post_mouse, p, event, Quartz.kCGMouseButtonLeft, state)
            for state in (1, 2)
            for event in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp)
        )

    def drag(
        self, start: Point, end: Point, *, button: str = "left", method: str = "input"
    ) -> None:
        _check_method(method)
        cg_button, down, up, dragged = _mouse_events(button)
        _post_mouse(start, Quartz.kCGEventMouseMoved, cg_button)
        _post_mouse(start, down, cg_button, click_state=1)
        with input_already_sent():
            time.sleep(0.05)
            try:
                for p in drag_points(start, end):
                    _post_mouse(p, dragged, cg_button)
                    time.sleep(0.01)
            except Exception:
                _post_mouse(end, up, cg_button)
                raise
            _post_mouse(end, dragged, cg_button)
            _post_mouse(end, up, cg_button)

    def type_text(self, text: str) -> str:
        def key(code: int) -> list[Callable[[], None]]:
            return [
                functools.partial(_post_key, code, True),
                functools.partial(_post_key, code, False),
            ]

        def press_enter() -> None:
            send_in_order(key(_MAC_KEY_CODES["enter"]))

        def type_line(line: str) -> None:
            sends: list[Callable[[], None]] = []
            for ch in line:
                if ch == "\t":
                    sends += key(_MAC_KEY_CODES["tab"])
                elif ch != "\r":
                    sends.append(functools.partial(_post_text, ch))
            send_in_order(sends)

        return type_lines(
            text, press_enter=press_enter, type_line=type_line, focused_control=self.focused_control
        )

    def press_key(self, key: str) -> None:
        try:
            parts = parse_chord(key)
        except ValueError as exc:
            raise ProviderError(str(exc)) from None
        mods, codes = _chord_keys(parts)
        # Post the modifier keydowns too (some apps ignore flags alone); each
        # event carries the flags of the modifiers held at that moment.
        held = 0
        pressed: list[tuple[int, int]] = []
        posted = False  # a failure after this leaves the chord partly sent

        def post(code: int, down: bool, flags: int) -> None:
            nonlocal posted
            _post_key(code, down, flags)
            posted = True

        try:
            try:
                for name in mods:
                    code, flag = _MODIFIERS[name]
                    held |= flag
                    post(code, True, held)
                    pressed.append((code, flag))
                for code in codes:
                    extra = _KEY_EXTRA_FLAGS.get(code, 0)
                    post(code, True, held | extra)
                    post(code, False, held | extra)
            finally:
                for code, flag in reversed(pressed):
                    held &= ~flag
                    post(code, False, held)
        except ProviderError:
            if not posted:
                raise
            with input_already_sent():
                raise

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
