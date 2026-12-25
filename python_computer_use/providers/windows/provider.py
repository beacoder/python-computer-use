"""``WindowsProvider``: UIA for the accessibility tree, SendInput for input."""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wt
import functools
import time
from collections.abc import Iterator
from typing import Any

from python_computer_use.core.keys import VK, parse_chord, utf16_units
from python_computer_use.core.monitors import pack_point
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
    DRAG_MAX_STEPS,
    LOCATE_TIMEOUT_S,
    TREE_TIMEOUT_S,
    SharedProvider,
    ancestor_pids,
    capture_screenshot,
    drag_points,
    input_already_sent,
    locate_result,
    process_name,
    send_in_order,
    type_lines,
    uses_messages,
)
from python_computer_use.providers.base import (
    AmbiguousElementError,
    ElementNotFoundError,
    OutcomeUnknownError,
    ProviderError,
    ProviderUnavailableError,
    WindowNotFoundError,
)
from python_computer_use.providers.windows._uia import (
    UIA_CONTROL_TYPE_NAMES,
    UIA_EXPAND_COLLAPSE,
    UIA_INVOKE,
    UIA_SCROLL_ITEM,
    UIA_SELECTION_ITEM,
    UIA_TOGGLE,
    UIA_VALUE,
    UIA_WINDOW,
    _cached_root,
    _element_props,
    _find_all,
    _first_child,
    _get_uia,
    _next_sibling,
    _pat_prop,
    _search_condition,
    _to_element,
    _Uia,
    _walk,
)
from python_computer_use.providers.windows._win32 import (
    _INPUT,
    _TERMINAL_CLASSES,
    _TERMINAL_HOSTS,
    ASFW_ANY,
    GW_OWNER,
    MK_LBUTTON,
    MOUSE_BUTTONS,
    MOUSEEVENTF_ABSMOVE,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_WHEEL,
    POSTED_BUTTONS,
    SW_MAXIMIZE,
    SW_RESTORE,
    SWP_NOACTIVATE,
    SWP_NOZORDER,
    WM_LBUTTONDBLCLK,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MOUSEHWHEEL,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    _client_origin,
    _console_host_window,
    _enum_monitors,
    _hwnd_at,
    _hwnd_or_raise,
    _input_click,
    _key_input,
    _mouse_input,
    _normal_rect,
    _owned_by,
    _post,
    _post_click,
    _root_window,
    _send,
    _to_absolute,
    _unicode_input,
    _window_class,
    _window_pid,
    kernel32,
    user32,
)

# Bounds for _locate's identity search.  A stale ref must fail fast rather
# than walk an unbounded tree; these are generous enough for real apps
# (Notepad ~100 nodes, Excel a few thousand) while capping worst-case cost.
_LOCATE_MAX_ELEMENTS = 5000
_LOCATE_MAX_DEPTH = 40


def _issue(call: Any, element: Element, method: str, *args: Any) -> None:
    """Issue a UIA pattern call; raise OutcomeUnknownError if it raises.

    Once issued, the app may have acted on it before the call failed (a
    COMError from a busy or modal-blocked app, a timeout): it is never
    retried or degraded, and the caller must observe first.
    """
    try:
        call(*args)
    except Exception as exc:
        raise OutcomeUnknownError(
            f"{method} on {element.role}/{element.name!r} raised "
            f"{type(exc).__name__}: {exc}; it may have taken effect"
        ) from exc


class WindowsProvider(SharedProvider):
    def __init__(self) -> None:
        super().__init__()
        self._uia = None
        # window_id -> (hwnd, pid); HWNDs are reused, so the pid guards the id.
        self._hwnds: dict[str, tuple[int, int]] = {}
        self._ids: dict[int, str] = {}
        self._next_hwnd = 1

    def _node_alive(self, node: Any, element: Element) -> bool:
        """Cached node is still *element*: RuntimeId, identity (raw name may be empty), rect.

        One round trip when a cache request exists; removed controls report an empty rect.
        """
        uia = self._get_uia()
        try:
            if uia.probe is not None:
                node = node.BuildUpdatedCache(uia.probe)
                rid = node.GetCachedPropertyValue(30000)
                pre = "Cached"
            else:
                rid = node.GetRuntimeId()
                pre = "Current"
            if tuple(int(v) for v in rid) != element.runtime_id:
                return False
            ctype = int(getattr(node, pre + "ControlType"))
            name = getattr(node, pre + "Name") or ""
            aid = getattr(node, pre + "AutomationId") or ""
            r = getattr(node, pre + "BoundingRectangle")
        except Exception:
            return False
        role, want_name, want_aid = element.identity
        if UIA_CONTROL_TYPE_NAMES.get(ctype, f"control_{ctype}") != role or aid != want_aid:
            return False
        if name not in (want_name, ""):
            return False
        return r.right - r.left > 0 and r.bottom - r.top > 0

    def _under_root(self, node: Any, root: Any) -> bool:
        """True when *node* is still in *root*'s control-view subtree (parent walk)."""
        uia = self._get_uia()
        try:
            root_rid = tuple(int(v) for v in root.GetRuntimeId())
        except Exception:
            return False
        current = node
        for _ in range(_LOCATE_MAX_DEPTH):
            try:
                if uia.rid_probe is not None:
                    current = uia.walker.GetParentElementBuildCache(current, uia.rid_probe)
                    rid = None if not current else current.GetCachedPropertyValue(30000)
                else:
                    current = uia.walker.GetParentElement(current)
                    rid = None if not current else current.GetRuntimeId()
            except Exception:
                return False
            if not current or rid is None:
                return False
            if tuple(int(v) for v in rid) == root_rid:
                return True
        return False

    @property
    def platform_name(self) -> str:
        return "windows"

    def _get_uia(self) -> _Uia:
        if self._uia is None:
            try:
                self._uia = _get_uia()
            except Exception as exc:
                raise ProviderUnavailableError(
                    f"UI Automation failed to start: {type(exc).__name__}: {exc}"
                ) from exc
        return self._uia

    def _focused_element(self) -> tuple[Any, str]:
        """(focused element or None, accessor prefix): one cached call when possible."""
        uia = self._get_uia()
        if uia.focus is not None:
            try:
                el = uia.auto.GetFocusedElementBuildCache(uia.focus)
                if el is None or not el:
                    return el, "Cached"
                # A local read: raises when the cache was not filled (e.g. the
                # element is outside the request's control-view filter).
                el.CachedControlType  # noqa: B018
                el.GetCachedPropertyValue(30000)
                return el, "Cached"
            except Exception:
                pass  # refused or not cached: read live below
        return uia.auto.GetFocusedElement(), "Current"

    def focused_control(self) -> dict[str, Any] | None:
        """The control that owns keyboard focus right now (UIA focused element).

        Deliberately lightweight: one GetFocusedElement call (with a cache
        request, it carries all properties) plus the four properties an agent
        needs to tell "where would my text land?" — role, name, automation id
        and (when the element exposes a value pattern) the current value.
        Never walks the tree; returns None when UIA cannot answer (secure
        desktop, no foreground focus, COM error).
        """
        try:
            uia = self._get_uia()
            el, pre = self._focused_element()
            if el is None or not el:
                return None
            ctype = int(getattr(el, pre + "ControlType"))
            info: dict[str, Any] = {
                "role": UIA_CONTROL_TYPE_NAMES.get(ctype, f"control_{ctype}"),
                "name": getattr(el, pre + "Name") or "",
                "automation_id": getattr(el, pre + "AutomationId") or "",
            }
        except Exception:
            return None
        try:
            cached = pre == "Cached"
            pat = el.GetCachedPattern(UIA_VALUE) if cached else el.GetCurrentPattern(UIA_VALUE)
            if pat is not None and pat:
                p = pat.QueryInterface(uia.mod.IUIAutomationValuePattern)
                info["value"] = _pat_prop(p, "Value", cached) or ""
        except Exception:
            pass
        return info

    def focus_contains(self, element: Element) -> bool | None:
        """True when keyboard focus is on *element* or a descendant.

        Fast path: identity + RuntimeId match. Otherwise walk up from the
        focused element (capped 64 levels) comparing RuntimeIds; with cache
        requests each level is one call. Uses RuntimeId, not object identity
        (comtypes wraps each access in a fresh object). Returns None when UIA
        cannot answer.
        """
        try:
            uia = self._get_uia()
            focused, pre = self._focused_element()
            if focused is None or not focused:
                return None

            def rid_of(node: Any, prefix: str) -> tuple[int, ...]:
                raw = (
                    node.GetCachedPropertyValue(30000)
                    if prefix == "Cached"
                    else (node.GetRuntimeId())
                )
                return tuple(int(v) for v in raw)

            try:
                focused_rid = rid_of(focused, pre)
            except Exception:
                return None
            try:
                ctype = int(getattr(focused, pre + "ControlType"))
                focused_identity = (
                    UIA_CONTROL_TYPE_NAMES.get(ctype, f"control_{ctype}"),
                    getattr(focused, pre + "Name") or "",
                    getattr(focused, pre + "AutomationId") or "",
                )
            except Exception:
                focused_identity = None
            # Fast path: focus is the clicked control itself.
            if focused_identity == element.identity and (
                not element.runtime_id or element.runtime_id == focused_rid
            ):
                return True
            if not element.runtime_id:
                return None
            if focused_rid == element.runtime_id:
                return True
            node, node_pre = focused, pre
            for _ in range(64):
                try:
                    if uia.parent_probe is not None:
                        try:
                            node = uia.walker.GetParentElementBuildCache(node, uia.parent_probe)
                            node_pre = "Cached"
                        except Exception:
                            node = uia.walker.GetParentElement(node)
                            node_pre = "Current"
                    else:
                        node = uia.walker.GetParentElement(node)
                        node_pre = "Current"
                except Exception:
                    return None
                if node is None or not node:
                    return None
                try:
                    # Same order as before: the window boundary ends the walk first.
                    if int(getattr(node, node_pre + "ControlType")) == UIA_WINDOW:
                        return False
                    if rid_of(node, node_pre) == element.runtime_id:
                        return True
                except Exception:
                    return None
            return None
        except (ProviderError, ElementNotFoundError, AmbiguousElementError):
            return None
        except Exception:
            return None

    # --- Windows -----------------------------------------------------------

    def _register_hwnd(self, hwnd: int) -> str:
        pid = _window_pid(hwnd)
        wid = self._ids.get(hwnd)
        if wid is not None and self._hwnds[wid][1] == pid:
            return wid
        if wid is not None:
            self._forget(wid)  # the HWND now belongs to another process's window
        wid = f"w{self._next_hwnd}"
        self._next_hwnd += 1
        self._hwnds[wid] = (hwnd, pid)
        self._ids[hwnd] = wid
        return wid

    def _forget(self, window_id: str) -> None:
        hwnd, _ = self._hwnds.pop(window_id)
        if self._ids.get(hwnd) == window_id:
            del self._ids[hwnd]
        self._drop_window(window_id)

    def _hwnd(self, window_id: str) -> int:
        try:
            hwnd, pid = self._hwnds[window_id]
        except KeyError:
            raise WindowNotFoundError(f"Unknown window_id: {window_id}") from None
        if not user32.IsWindow(hwnd) or _window_pid(hwnd) != pid:
            # Closed; a reused HWND must not make the old id point at a new window.
            self._forget(window_id)
            raise WindowNotFoundError(f"Window {window_id} was closed")
        return hwnd

    def _window_info(self, hwnd: int) -> WindowInfo | None:
        if not user32.IsWindowVisible(hwnd):
            return None
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        # Registering first re-checks the pid, so a cached name never outlives its process.
        window_id = self._register_hwnd(hwnd)
        name = self._process_name_for(window_id, self._hwnds[window_id][1], process_name)
        is_active = user32.GetForegroundWindow() == hwnd
        return WindowInfo(
            window_id=window_id,
            title=title,
            process_name=name,
            rect=Rect(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
            is_active=is_active,
            is_visible=True,
        )

    def list_windows(self) -> list[WindowInfo]:
        # Local list: a shared attribute is not safe across threads.
        hwnds: list[int] = []
        enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)(
            lambda hwnd, _: (hwnds.append(hwnd), True)[1]
        )
        user32.EnumWindows(enum_proc, 0)
        result = []
        for hwnd in hwnds:
            info = self._window_info(hwnd)
            if info is not None:
                result.append(info)
        return result

    def owner_window_id(self, window_id: str) -> str | None:
        owner = user32.GetWindow(self._hwnd(window_id), GW_OWNER)
        return self._register_hwnd(owner) if owner else None

    def get_active_window(self) -> WindowInfo | None:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        return self._window_info(hwnd)

    def get_window_info(self, window_id: str) -> WindowInfo:
        info = self._window_info(self._hwnd(window_id))
        if info is None:
            raise WindowNotFoundError(f"Window {window_id} not found or hidden")
        return info

    def activate_window(self, window_id: str) -> None:
        """Bring the window to the foreground, escalating until it sticks.

        ``SetForegroundWindow`` is refused when the calling process does not
        own the foreground (foreground-lock rules) — the call returns without
        an error and focus never moves. The escalation below: allow the hand
        -over and attach to the foreground thread's input queue, then fall
        back to an ALT tap (a keyboard event unlocks the rule) and finally to
        minimize+restore. Verification is the caller's job (``Window.activate``
        polls ``is_active`` and retries).
        """
        hwnd = self._hwnd(window_id)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        if user32.GetForegroundWindow() == hwnd:
            return
        user32.AllowSetForegroundWindow(ASFW_ANY)
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        if user32.GetForegroundWindow() == hwnd:
            return
        # ALT tap unlocks SetForegroundWindow's foreground lock.
        _send([_key_input(VK["alt"]), _key_input(VK["alt"], up=True)])
        user32.SetForegroundWindow(hwnd)
        if user32.GetForegroundWindow() == hwnd:
            return
        # Last resort: minimizing/restoring makes the shell re-evaluate z-order.
        user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)

    # --- Monitors / placement ----------------------------------------------

    def list_monitors(self) -> list[Monitor]:
        return _enum_monitors()

    def move_window(self, window_id: str, rect: Rect, *, maximize: bool | None = None) -> None:
        """Move/resize the window, keeping its maximize state unless told otherwise.

        A maximized window ignores SetWindowPos (Windows re-applies the zoom
        rect), so it is restored first, positioned, then maximized again —
        which fills the monitor it now sits on. A minimized window is
        restored first and may come back maximized.
        """
        hwnd = self._hwnd(window_id)
        was_maximized = bool(user32.IsZoomed(hwnd))
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
            was_maximized = was_maximized or bool(user32.IsZoomed(hwnd))
        keep_maximized = was_maximized if maximize is None else maximize
        if user32.IsZoomed(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        if not user32.SetWindowPos(
            hwnd,
            None,
            rect.left,
            rect.top,
            rect.width,
            rect.height,
            SWP_NOZORDER | SWP_NOACTIVATE,
        ):
            raise ProviderError(
                f"SetWindowPos failed for window {window_id} (error {ctypes.get_last_error()})"  # type: ignore[attr-defined]
            )
        if keep_maximized:
            user32.ShowWindow(hwnd, SW_MAXIMIZE)

    def restored_rect(self, window_id: str) -> Rect:
        hwnd = self._hwnd(window_id)
        rect = _normal_rect(hwnd)
        if rect is None:
            raise ProviderError(
                f"GetWindowPlacement failed for window {window_id} "
                f"(error {ctypes.get_last_error()})"  # type: ignore[attr-defined]
            )
        return rect

    def terminal_window_id(self) -> str | None:
        """The visible window of the terminal/IDE that hosts this process.

        Three routes, most reliable first:
        1. This process's console window (``GetConsoleWindow``) — the terminal
           window itself for conhost, the hosting window for Windows Terminal.
        2. This process's ancestors (the MCP server is spawned by the client,
           which is spawned by the terminal): a known terminal window class
           first, then the nearest ancestor, then the largest window (a VS
           Code main window rather than one of its palettes).
        3. The foreground window, but only when its process is a known
           terminal/IDE host — a launcher that exited cuts the ppid chain, and
           accepting any foreground window would mistake the controlled app
           for the terminal and move it off its own monitor.

        Returns None when nothing matches, so callers skip relocation instead
        of guessing.
        """
        hwnd = _console_host_window()
        if hwnd:
            return self._register_hwnd(hwnd)
        ancestors = ancestor_pids()
        if not ancestors:
            return None
        found: list[tuple[tuple[bool, int, int], int]] = []

        def _cb(hwnd: Any, _data: Any) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
                return True
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value not in ancestors:
                return True
            r = wt.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            score = (
                _window_class(hwnd) not in _TERMINAL_CLASSES,
                ancestors.index(pid.value),
                -area,
            )
            found.append((score, hwnd))
            return True

        proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)(_cb)
        user32.EnumWindows(proc, 0)
        if found:
            found.sort()
            return self._register_hwnd(found[0][1])
        # The ancestry walk found no window: a launcher between the terminal
        # and this process has exited (Windows leaves the ppid pointing at the
        # dead pid, so the chain is cut). The terminal is then whatever
        # terminal/IDE host currently has the foreground.
        hwnd = user32.GetForegroundWindow()
        if hwnd and user32.IsWindowVisible(hwnd):
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if process_name(pid.value).lower() in _TERMINAL_HOSTS:
                return self._register_hwnd(hwnd)
        return None

    # --- Accessibility -----------------------------------------------------

    def _root_element(self, window_id: str):
        hwnd = self._hwnd(window_id)
        try:
            return self._get_uia().auto.ElementFromHandle(hwnd)
        except Exception as exc:
            raise ElementNotFoundError(
                f"cannot read the UIA tree root of window {window_id} (hwnd {hwnd}): "
                f"{type(exc).__name__}: {exc}. The window may have closed or been "
                "recreated (e.g. a browser tab change); re-run list_windows and use "
                "the fresh window_id."
            ) from exc

    def capture_tree(
        self,
        window_id: str,
        *,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> TreeCapture:
        uia = self._get_uia()
        root, cached = _cached_root(uia, self._root_element(window_id))
        truncated: list[bool] = [False]
        deadline = time.monotonic() + TREE_TIMEOUT_S

        def items() -> Iterator[tuple[Any, Any, Element | None]]:
            for node, parent in _walk(
                uia, root, max_depth, max_elements, include_offscreen, truncated, cached, deadline
            ):
                props = _element_props(node, uia.mod, cached)
                yield node, parent, None if props is None else _to_element(props, window_id)

        elements = self._collect_tree(items())
        return TreeCapture(elements=elements, truncated=truncated[0])

    def _locate_uncached(self, root: Any, element: Element) -> Any:
        """In-app FindAll, else a walk (the cached-node path is ``SharedProvider._locate``)."""
        try:
            node = self._locate_fast(root, element)
        except (AmbiguousElementError, ElementNotFoundError):
            raise
        except Exception:
            node = None  # FindAll unavailable or failed: walk instead
        if node is None:
            node = self._locate_walk(root, element)
        return node

    def _locate_fast(self, root: Any, element: Element):
        uia = self._get_uia()
        role, name, aid = element.identity
        cond, _, _ = _search_condition(uia, role, name, aid, include_offscreen=True, use_name=False)
        if cond is None:
            raise ElementNotFoundError(f"Element {element.role}/{element.name!r} no longer in tree")
        nodes, cached = _find_all(uia, root, cond)
        matches: list[Any] = []
        for node in nodes:
            props = _element_props(node, uia.mod, cached)
            if props is None or (props["role"], props["name"], props["aid"]) != element.identity:
                continue
            if element.runtime_id and props["runtime_id"] == element.runtime_id:
                return node
            matches.append(node)
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise AmbiguousElementError(
                f"{len(matches)} live elements match {element.role}/{element.name!r} "
                f"(aid={element.automation_id!r}) and none carries the original "
                "RuntimeId; refusing to guess which one was meant"
            )
        raise ElementNotFoundError(f"Element {element.role}/{element.name!r} no longer in tree")

    def read_element(self, element: Element) -> Element:
        uia = self._get_uia()
        node = self._locate(self._root_element(element.window_id), element)
        # Cached props, like capture_tree: uncached reads apply LabeledBy to
        # every role, so the identity (and the next _locate) would differ.
        node, cached = _cached_root(uia, node)
        props = _element_props(node, uia.mod, cached)
        if props is None:
            raise ElementNotFoundError(f"Element {element.role}/{element.name!r} no longer in tree")
        return _to_element(props, element.window_id, element.parent_ref)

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
        uia = self._get_uia()
        cond, name_in, aid_in = _search_condition(uia, role, name, automation_id, include_offscreen)
        if cond is None:
            return []
        nodes, cached = _find_all(uia, self._root_element(window_id), cond)
        out: list[Element] = []
        for node in nodes:
            props = _element_props(node, uia.mod, cached)
            if (
                props is None
                or (name is not None and not name_in and props["name"] != name)
                or (automation_id is not None and not aid_in and props["aid"] != automation_id)
            ):
                continue
            r = props["rect"]
            if not include_offscreen and (r.width <= 0 or r.height <= 0):
                continue
            out.append(_to_element(props, window_id))
            if len(out) >= max_results:
                break
        return out

    def _locate_walk(self, root: Any, element: Element):
        """Re-locate a snapshot element against the live UIA tree.

        Two-stage matching:
        1. Identity (role, name, automation_id) — the stored, stable key.
        2. RuntimeId — a fast disambiguator. It is unique within the app's
           process lifetime, so when several nodes share an identity (two
           "OK" buttons, identical list rows) the one whose RuntimeId still
           matches is the same control the snapshot saw.

        Failing on ambiguity instead of returning the first match matters:
        a stale ref silently resolving to a different control is worse than
        an error — the agent would click the wrong button.

        Bounded on purpose. ``_element_props`` costs several COM round-trips
        per node, so an uncapped walk over a large app (a browser, an IDE)
        can take minutes before it gives up. The caps keep a stale ref from
        turning into a hang: past them we report the element as gone, which
        is the same outcome the caller would eventually get anyway.
        """
        uia = self._get_uia()
        root, cached = _cached_root(uia, root)
        pre = "Cached" if cached else "Current"
        want_role, want_name, want_aid = element.identity
        want_rid = element.runtime_id
        matches: list[Any] = []
        stack: list[tuple[Any, int]] = [(root, 0)]
        visited = 0
        hit_cap = False
        deadline = time.monotonic() + LOCATE_TIMEOUT_S
        while stack and len(matches) < 2:
            node, depth = stack.pop()
            visited += 1
            if visited > _LOCATE_MAX_ELEMENTS or time.monotonic() > deadline:
                hit_cap = True
                break
            try:
                # A raw Name of "" may still match: the stored name can come from LabeledBy.
                if (getattr(node, pre + "Name") or "") in (want_name, "") and (
                    getattr(node, pre + "AutomationId") or ""
                ) == want_aid:
                    props = _element_props(node, uia.mod, cached)
                    if (
                        props is not None
                        and (
                            props["role"],
                            props["name"],
                            props["aid"],
                        )
                        == element.identity
                    ):
                        matches.append(node)
                        # A matching RuntimeId proves this is the same
                        # control the snapshot saw — return immediately.
                        if want_rid and props["runtime_id"] == want_rid:
                            return node
            except Exception:
                pass
            if depth >= _LOCATE_MAX_DEPTH:
                continue
            try:
                child = _first_child(uia, node) if cached else uia.walker.GetFirstChildElement(node)
            except Exception:
                continue
            if child is not None:
                stack.append((child, depth + 1))
                sib = child
                while True:
                    try:
                        sib = (
                            _next_sibling(uia, sib)
                            if cached
                            else (uia.walker.GetNextSiblingElement(sib))
                        )
                    except Exception:
                        break
                    if sib is None:
                        break
                    stack.append((sib, depth + 1))
        return locate_result(matches, hit_cap, element, max_elements=_LOCATE_MAX_ELEMENTS)

    def click_element(self, element: Element) -> None:
        uia = self._get_uia()
        root = self._root_element(element.window_id)
        node = self._locate(root, element, for_action=True)
        # Probe (side-effect free): Invoke, then Toggle, then SelectionItem.
        chosen: tuple[Any, str] | None = None
        for pid, iface, method in (
            (UIA_INVOKE, "IUIAutomationInvokePattern", "Invoke"),
            (UIA_TOGGLE, "IUIAutomationTogglePattern", "Toggle"),
            (UIA_SELECTION_ITEM, "IUIAutomationSelectionItemPattern", "Select"),
        ):
            try:
                pat = node.GetCurrentPattern(pid)
                if pat is None or not pat:
                    continue
                chosen = (pat.QueryInterface(getattr(uia.mod, iface)), method)
            except Exception:
                continue
            break
        # Act: once issued, never fall back; it may have taken effect.
        if chosen is not None:
            pattern, method = chosen
            _issue(getattr(pattern, method), element, method)
            return
        # No actionable pattern: click the LIVE rect's center, scrolled into view.
        with contextlib.suppress(Exception):
            if bool(node.CurrentIsOffscreen):
                pat = node.GetCurrentPattern(UIA_SCROLL_ITEM)
                if pat:
                    pat.QueryInterface(uia.mod.IUIAutomationScrollItemPattern).ScrollIntoView()
        try:
            r = node.CurrentBoundingRectangle
            live = Rect(int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
        except Exception:
            live = element.rect
        x, y = live.center.x, live.center.y
        # Real input hits whatever is on top: refuse if that isn't the target window.
        target = self._hwnd(element.window_id)
        if not _owned_by(_root_window(_hwnd_at(x, y)), target):
            raise ProviderError(
                f"({x}, {y}) is covered by another window or outside {element.window_id}; "
                "activate_window first"
            )
        self.click(x, y)

    def set_value(self, element: Element, value: str) -> None:
        uia = self._get_uia()
        root = self._root_element(element.window_id)
        node = self._locate(root, element, for_action=True)
        try:
            val = node.GetCurrentPattern(UIA_VALUE)
        except Exception:
            val = None
        # comtypes returns a NULL POINTER wrapper when the element does not
        # support the pattern, so check the pointer itself, not just None.
        if val is None or not val:
            raise ProviderError(f"Element {element.name!r} does not support ValuePattern")
        pattern = val.QueryInterface(uia.mod.IUIAutomationValuePattern)
        _issue(pattern.SetValue, element, "SetValue", value)

    def get_value(self, element: Element) -> str:
        uia = self._get_uia()
        root = self._root_element(element.window_id)
        node = self._locate(root, element)
        try:
            val = node.GetCurrentPattern(UIA_VALUE)
        except Exception:
            val = None
        if val is None or not val:
            raise ProviderError(f"Element {element.name!r} does not support ValuePattern")
        return val.QueryInterface(uia.mod.IUIAutomationValuePattern).CurrentValue or ""

    def _pattern_node(self, element: Element, pattern_id: int, pattern_name: str):
        uia = self._get_uia()
        root = self._root_element(element.window_id)
        node = self._locate(root, element, for_action=True)
        try:
            pat = node.GetCurrentPattern(pattern_id)
        except Exception:
            pat = None
        if pat is None or not pat:
            raise ProviderError(f"Element {element.name!r} does not support {pattern_name}")
        return uia, pat

    def toggle(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_TOGGLE, "TogglePattern")
        _issue(pat.QueryInterface(uia.mod.IUIAutomationTogglePattern).Toggle, element, "Toggle")

    def select(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_SELECTION_ITEM, "SelectionItemPattern")
        _issue(
            pat.QueryInterface(uia.mod.IUIAutomationSelectionItemPattern).Select, element, "Select"
        )

    def scroll_into_view(self, element: Element) -> None:
        try:
            uia, pat = self._pattern_node(element, UIA_SCROLL_ITEM, "ScrollItemPattern")
        except (ElementNotFoundError, AmbiguousElementError):
            raise
        except ProviderError as exc:
            raise ProviderError(f"{exc}; scroll its container with action='scroll'") from None
        pat.QueryInterface(uia.mod.IUIAutomationScrollItemPattern).ScrollIntoView()

    def get_children(self, element: Element, limit: int | None = None) -> list[Element]:
        """Direct children, read cached like ``capture_tree`` so identities match on re-locate."""
        uia = self._get_uia()
        root = self._root_element(element.window_id)
        node = self._locate(root, element)
        node, cached = _cached_root(uia, node)
        children: list[Element] = []
        try:
            child = _first_child(uia, node) if cached else uia.walker.GetFirstChildElement(node)
        except Exception:
            return children
        while child is not None and (limit is None or len(children) < limit):
            props = _element_props(child, uia.mod, cached)
            if props is not None:
                children.append(_to_element(props, element.window_id, element.ref))
            try:
                child = (
                    _next_sibling(uia, child) if cached else uia.walker.GetNextSiblingElement(child)
                )
            except Exception:
                break
        return children

    def expand(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_EXPAND_COLLAPSE, "ExpandCollapsePattern")
        _issue(
            pat.QueryInterface(uia.mod.IUIAutomationExpandCollapsePattern).Expand, element, "Expand"
        )

    def collapse(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_EXPAND_COLLAPSE, "ExpandCollapsePattern")
        _issue(
            pat.QueryInterface(uia.mod.IUIAutomationExpandCollapsePattern).Collapse,
            element,
            "Collapse",
        )

    # --- Vision ------------------------------------------------------------

    def screenshot(
        self,
        region: Rect | None = None,
        *,
        max_width: int = 0,
        image_format: str = "png",
        quality: int = 85,
    ) -> Screenshot:
        """Capture the screen.

        Coordinate conventions (all Rects in this library follow them):
        - Screen coordinates are in the VIRTUAL DESKTOP space: the origin
          (0, 0) is the top-left of the PRIMARY monitor. Monitors to the
          left of the primary have NEGATIVE left/top values; monitors below
          have larger top values.
        - The process is Per-Monitor-V2 DPI aware (set at module import), so
          all coordinates are PHYSICAL pixels, not scaled ones. A window at
          150% scaling reports its true pixel rect; no conversion is needed
          to pass it to screenshot_region or click.
        - ``region=None`` captures the ENTIRE virtual desktop (all monitors,
          including negative-coordinate areas). mss's monitors[0] is exactly
          that bounding box; monitors[1] is only the primary monitor and
          must NOT be used for the "whole screen" case.
        - ``region`` is any arbitrary rect in virtual-desktop coordinates;
          it may span monitors and may have negative left/top.

        Image options: ``max_width`` caps the encoded width (0 = no limit,
        downscaling never upscales), ``image_format`` is ``"png"`` or
        ``"jpeg"`` and ``quality`` is the JPEG quality. ``Screenshot.rect``
        stays in virtual-desktop coordinates regardless of scaling;
        ``Screenshot.scale`` carries image_width / rect.width.
        """
        return capture_screenshot(
            region, max_width=max_width, image_format=image_format, quality=quality
        )

    # --- Input -------------------------------------------------------------

    def click(self, x: int, y: int, *, button: str = "left", method: str = "input") -> None:
        if uses_messages(method):
            _post_click(_hwnd_or_raise(x, y), x, y, button)
            return
        _input_click(Point(x, y), button, count=1)

    def double_click(self, x: int, y: int, *, method: str = "input") -> None:
        if uses_messages(method):
            hwnd = _hwnd_or_raise(x, y)
            ox, oy = _client_origin(hwnd)
            lparam = pack_point(x - ox, y - oy)
            _post(hwnd, WM_MOUSEMOVE, 0, lparam)
            send_in_order(
                functools.partial(_post, hwnd, msg, wparam, lparam)
                for msg, wparam in (
                    (WM_LBUTTONDOWN, MK_LBUTTON),
                    (WM_LBUTTONUP, 0),
                    (WM_LBUTTONDBLCLK, MK_LBUTTON),
                    (WM_LBUTTONUP, 0),
                )
            )
            return
        _input_click(Point(x, y), "left", count=2)

    def drag(
        self, start: Point, end: Point, *, button: str = "left", method: str = "input"
    ) -> None:
        if uses_messages(method):
            self._post_drag(_hwnd_or_raise(start.x, start.y), start, end, button)
            return
        down, up = MOUSE_BUTTONS[button]
        _send([_mouse_input(MOUSEEVENTF_ABSMOVE, *_to_absolute(start)), _mouse_input(down)])
        with input_already_sent():
            try:
                time.sleep(0.05)
                for p in drag_points(start, end):
                    _send([_mouse_input(MOUSEEVENTF_ABSMOVE, *_to_absolute(p))])
                    time.sleep(0.01)
            except Exception:
                with contextlib.suppress(Exception):
                    _send([_mouse_input(up)])
                raise
            _send([_mouse_input(MOUSEEVENTF_ABSMOVE, *_to_absolute(end)), _mouse_input(up)])

    def _post_drag(self, hwnd: int, start: Point, end: Point, button: str) -> None:
        pdown, pup, mk = POSTED_BUTTONS[button]
        ox, oy = _client_origin(hwnd)
        sx, sy = start.x - ox, start.y - oy
        ex, ey = end.x - ox, end.y - oy
        try:
            _post(hwnd, WM_MOUSEMOVE, 0, pack_point(sx, sy))
            _post(hwnd, pdown, mk, pack_point(sx, sy))
            with input_already_sent():
                time.sleep(0.05)
                # Capped: one move per pixel made long drags take seconds.
                steps = min(max(abs(ex - sx), abs(ey - sy)), DRAG_MAX_STEPS)
                for i in range(1, steps + 1):
                    ix = sx + (ex - sx) * i // steps
                    iy = sy + (ey - sy) * i // steps
                    _post(hwnd, WM_MOUSEMOVE, mk, pack_point(ix, iy))
                    time.sleep(0.01)
                _post(hwnd, WM_MOUSEMOVE, mk, pack_point(ex, ey))
                _post(hwnd, pup, 0, pack_point(ex, ey))
        except ProviderError:
            # A partial drag leaves the button "pressed" in the app: release it.
            with contextlib.suppress(Exception):
                _post(hwnd, pup, 0, pack_point(ex, ey))
            raise

    def type_text(self, text: str) -> str:
        def press_enter() -> None:
            _send([_key_input(VK["enter"]), _key_input(VK["enter"], up=True)])

        def type_line(line: str) -> None:
            inputs: list[_INPUT] = []
            for ch in line:
                if ch == "\t":
                    inputs.append(_key_input(VK["tab"]))
                    inputs.append(_key_input(VK["tab"], up=True))
                elif ch != "\r":
                    # Characters above U+FFFF (emoji) go as a surrogate pair.
                    for unit in utf16_units(ch):
                        inputs.append(_unicode_input(unit, up=False))
                        inputs.append(_unicode_input(unit, up=True))
            send_in_order(
                functools.partial(_send, inputs[i : i + 50]) for i in range(0, len(inputs), 50)
            )

        return type_lines(
            text, press_enter=press_enter, type_line=type_line, focused_control=self.focused_control
        )

    def press_key(self, key: str) -> None:
        try:
            parts = parse_chord(key)
        except ValueError as exc:
            raise ProviderError(str(exc)) from None
        vks: list[int] = []
        for p in parts:
            vk = VK.get(p)
            if vk is None and len(p) == 1:
                # A character: ask the active layout which key (and which
                # Shift/Ctrl/Alt state; AltGr = Ctrl+Alt) produces it.
                scan = user32.VkKeyScanW(ord(p))
                if scan != -1:
                    vk = scan & 0xFF
                    for bit, mod in ((0x100, "shift"), (0x200, "ctrl"), (0x400, "alt")):
                        if scan & bit and VK[mod] not in vks:
                            vks.append(VK[mod])
            if vk is None:
                raise ProviderError(f"Unknown key: {p!r}")
            vks.append(vk)
        _send([_key_input(vk) for vk in vks] + [_key_input(vk, up=True) for vk in reversed(vks)])

    def scroll(self, x: int, y: int, *, dx: int = 0, dy: int = 0, method: str = "input") -> None:
        if uses_messages(method):
            # WM_MOUSEWHEEL/HWHEEL: delta in HIWORD(wParam), screen coords in lParam.
            hwnd = _hwnd_or_raise(x, y)
            lparam = pack_point(x, y)
            if dy:
                _post(hwnd, WM_MOUSEWHEEL, ((dy * 120) & 0xFFFF) << 16, lparam)
            if dx:
                _post(hwnd, WM_MOUSEHWHEEL, ((dx * 120) & 0xFFFF) << 16, lparam)
            return
        inputs = [_mouse_input(MOUSEEVENTF_ABSMOVE, *_to_absolute(Point(x, y)))]
        if dy:
            inputs.append(_mouse_input(MOUSEEVENTF_WHEEL, data=dy * 120))
        if dx:
            inputs.append(_mouse_input(MOUSEEVENTF_HWHEEL, data=dx * 120))
        _send(inputs)
