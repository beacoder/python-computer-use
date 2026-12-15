from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wt
import os
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from python_computer_use.core.types import (
    Element,
    Point,
    Rect,
    Screenshot,
    WindowInfo,
)
from python_computer_use.providers.base import (
    DesktopProvider,
    ElementNotFoundError,
    ProviderError,
)

user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]

# --- DPI awareness must be set before any UIA/GDI call ----------------------

try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # type: ignore[attr-defined]
    except Exception:
        user32.SetProcessDPIAware()

# --- SendInput structures ----------------------------------------------------

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN = 0x0001, 0x0002
MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTDOWN = 0x0004, 0x0008
MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_WHEEL = 0x0010, 0x0800
MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_MIDDLEDOWN = 0x8000, 0x0020
MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_HWHEEL = 0x0040, 0x0100
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0002, 0x0004

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
# Bounds for _locate's identity search.  A stale ref must fail fast rather
# than walk an unbounded tree; these are generous enough for real apps
# (Notepad ~100 nodes, Excel a few thousand) while capping worst-case cost.
_LOCATE_MAX_ELEMENTS = 5000
_LOCATE_MAX_DEPTH = 40

WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0204, 0x0205, 0x0207, 0x0208
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x020A, 0x020E
MK_LBUTTON, MK_RBUTTON, MK_MBUTTON = 0x0001, 0x0002, 0x0010

# PostMessage equivalents of the MOUSEEVENTF_* codes above.
POSTED_BUTTONS = {
    "left": (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON),
    "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON),
    "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON),
}

MOUSE_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

VK = {
    "tab": 0x09,
    "return": 0x0D,
    "enter": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}
for _i in range(10):
    VK[str(_i)] = 0x30 + _i
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    VK[_c] = 0x41 + _i


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]


def _send(inputs: list[_INPUT]) -> None:
    n = len(inputs)
    arr = (_INPUT * n)(*inputs)
    sent = user32.SendInput(n, ctypes.byref(arr), ctypes.sizeof(_INPUT))
    if sent != n:
        raise ProviderError(f"SendInput sent {sent}/{n} (error {ctypes.get_last_error()})")  # type: ignore[attr-defined]


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
    inp = _INPUT(type=INPUT_MOUSE)
    inp.union.mi = _MOUSEINPUT(dx, dy, data, flags, 0, None)
    return inp


def _key_input(vk: int, up: bool = False) -> _INPUT:
    inp = _INPUT(type=INPUT_KEYBOARD)
    inp.union.ki = _KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, None)
    return inp


def _unicode_input(ch: str, up: bool = False) -> _INPUT:
    inp = _INPUT(type=INPUT_KEYBOARD)
    code = ord(ch)
    inp.union.ki = _KEYBDINPUT(0, code, KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0, None)
    return inp


def _virtual_screen() -> Rect:
    return Rect(
        user32.GetSystemMetrics(76),  # SM_XVIRTUALSCREEN
        user32.GetSystemMetrics(77),  # SM_YVIRTUALSCREEN
        user32.GetSystemMetrics(78),  # SM_CXVIRTUALSCREEN
        user32.GetSystemMetrics(79),  # SM_CYVIRTUALSCREEN,
    )


def _to_absolute(p: Point) -> tuple[int, int]:
    """Map virtual-screen coords to SendInput's 0..65535 space (multi-monitor safe)."""
    vs = _virtual_screen()
    x = int((p.x - vs.left) * 65535 / vs.width)
    y = int((p.y - vs.top) * 65535 / vs.height)
    return x, y


def _client_origin(hwnd: int) -> tuple[int, int]:
    """Screen-space origin of the window's client area (excludes title bar/borders).

    PostMessage mouse messages expect client-relative coordinates in lParam;
    using GetWindowRect would offset every click by the title-bar height.
    """
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y


def _hwnd_at(x: int, y: int) -> int:
    pt = wt.POINT(x, y)
    return user32.WindowFromPoint(pt)


def _post_click(hwnd: int, x: int, y: int, button: str) -> None:
    ox, oy = _client_origin(hwnd)
    lx, ly = x - ox, y - oy
    lparam = (ly << 16) | (lx & 0xFFFF)
    pdown, pup, mk = POSTED_BUTTONS[button]
    user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lparam)
    user32.PostMessageW(hwnd, pdown, mk, lparam)
    user32.PostMessageW(hwnd, pup, 0, lparam)


# --- UIA ---------------------------------------------------------------------

UIA_CONTROL_TYPE_NAMES = {
    50000: "button",
    50004: "calendar",
    50005: "checkbox",
    50006: "combobox",
    50007: "edit",
    50008: "hyperlink",
    50009: "image",
    50010: "list",
    50011: "listitem",
    50012: "menu",
    50013: "menuitem",
    50014: "progressbar",
    50015: "radiobutton",
    50016: "scrollbar",
    50017: "slider",
    50018: "spinner",
    50019: "splitbutton",
    50020: "statusbar",
    50021: "tab",
    50022: "tabitem",
    50023: "text",
    50024: "toolbar",
    50025: "tooltip",
    50026: "tree",
    50027: "treeitem",
    50028: "custom",
    50029: "group",
    50030: "thumb",
    50031: "datagrid",
    50032: "dataitem",
    50033: "document",
    50034: "splitpane",
    50035: "window",
    50036: "pane",
    50037: "table",
    50038: "titlebar",
    50039: "separator",
}

UIA_INVOKE, UIA_VALUE = 10000, 10002
UIA_TOGGLE, UIA_SELECTION_ITEM, UIA_EXPAND_COLLAPSE = 10015, 10010, 10005

PATTERN_NAMES = {
    UIA_INVOKE: "invoke",
    UIA_VALUE: "value",
    UIA_TOGGLE: "toggle",
    UIA_SELECTION_ITEM: "selection_item",
    UIA_EXPAND_COLLAPSE: "expand_collapse",
}


@dataclass
class _Uia:
    mod: Any
    auto: Any
    walker: Any


def _get_uia() -> _Uia:
    # comtypes generates the wrapper from the type library; the DLL must be
    # resolvable from the current directory, so copy it to a temp dir first.
    import shutil

    import comtypes.client  # type: ignore[import]

    src = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "UIAutomationCore.dll")
    dst = os.path.join(tempfile.gettempdir(), "UIAutomationCore.dll")
    if not os.path.exists(dst):
        shutil.copy2(src, dst)
    cwd = os.getcwd()
    os.chdir(tempfile.gettempdir())
    try:
        mod = comtypes.client.GetModule("UIAutomationCore.dll")
    finally:
        os.chdir(cwd)
    auto = comtypes.client.CreateObject(mod.CUIAutomation, interface=mod.IUIAutomation)
    return _Uia(mod=mod, auto=auto, walker=auto.ControlViewWalker)


def _element_props(el: Any, mod: Any) -> dict[str, Any] | None:
    # UIA nodes go stale mid-walk (windows open/close, controls detach);
    # property access on a dead node raises "NULL COM pointer access".
    # Skip such nodes rather than failing the whole capture.
    try:
        ctype = el.CurrentControlType
        role = UIA_CONTROL_TYPE_NAMES.get(ctype, f"control_{ctype}")
        name = el.CurrentName or ""
        aid = el.CurrentAutomationId or ""
        enabled = bool(el.CurrentIsEnabled)
        r = el.CurrentBoundingRectangle
    except Exception:
        return None
    rect = Rect(int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
    offscreen = bool(el.CurrentIsOffscreen)
    # Empty names are common (icons, unlabeled controls); LabeledBy gives the
    # associated label text, which is what a human would read.
    if not name:
        with contextlib.suppress(Exception):
            name = el.CurrentLabeledBy.CurrentName or ""
    patterns: list[str] = []
    states: list[str] = []
    value: str | None = None
    help_text = ""
    for pid, pname in PATTERN_NAMES.items():
        try:
            pat = el.GetCurrentPattern(pid)
        except Exception:
            continue
        if pat is None or not pat:
            continue
        patterns.append(pname)
        try:
            if pname == "value":
                value = pat.QueryInterface(mod.IUIAutomationValuePattern).CurrentValue or ""
            elif pname == "toggle":
                st = pat.QueryInterface(mod.IUIAutomationTogglePattern).ToggleState
                states.append(
                    {0: "unchecked", 1: "checked", 2: "indeterminate"}.get(int(st), "unknown")
                )
            elif pname == "selection_item":
                if bool(pat.QueryInterface(mod.IUIAutomationSelectionItemPattern).IsSelected):
                    states.append("selected")
            elif pname == "expand_collapse":
                st = pat.QueryInterface(mod.IUIAutomationExpandCollapsePattern).ExpandCollapseState
                # leafnode (2) carries no actionable info; only report real states.
                if int(st) in (0, 1):
                    states.append({0: "collapsed", 1: "expanded"}[int(st)])
        except Exception:
            pass
    with contextlib.suppress(Exception):
        help_text = el.CurrentHelpText or ""
    return {
        "role": role,
        "name": name,
        "aid": aid,
        "enabled": enabled,
        "rect": rect,
        "patterns": tuple(patterns),
        "value": value,
        "states": tuple(states),
        "help_text": help_text,
        "offscreen": offscreen,
    }


def _identity(role: str, name: str, aid: str) -> tuple[str, str, str]:
    return (role, name, aid)


def _walk(
    uia: _Uia, root, max_depth: int, max_elements: int, include_offscreen: bool
) -> Iterator[tuple[object, object | None]]:
    """Yield (uia_element, parent_element) in control view, depth-first."""
    stack: list[tuple[Any, Any, int]] = [(root, None, 0)]
    count = 0
    while stack:
        node, parent, depth = stack.pop()
        if count >= max_elements:
            return
        if not include_offscreen:
            try:
                if bool(node.CurrentIsOffscreen):
                    continue
                r = node.CurrentBoundingRectangle
                if r.right - r.left <= 0 or r.bottom - r.top <= 0:
                    continue
            except Exception:
                pass
        count += 1
        yield node, parent
        if depth >= max_depth:
            continue
        try:
            child = uia.walker.GetFirstChildElement(node)
        except Exception:
            continue
        if child is None:
            continue
        # push children in reverse so leftmost is processed first
        children = [child]
        sib = child
        while True:
            try:
                sib = uia.walker.GetNextSiblingElement(sib)
            except Exception:
                break
            if sib is None:
                break
            children.append(sib)
        for c in reversed(children):
            stack.append((c, node, depth + 1))


# --- Provider ------------------------------------------------------------------


class WindowsProvider(DesktopProvider):
    def __init__(self) -> None:
        self._uia = None
        self._hwnds: dict[str, int] = {}
        self._next_hwnd = 1

    @property
    def platform_name(self) -> str:
        return "windows"

    def _get_uia(self) -> _Uia:
        if self._uia is None:
            self._uia = _get_uia()
        return self._uia

    # --- Windows -----------------------------------------------------------

    def _register_hwnd(self, hwnd: int) -> str:
        for wid, h in self._hwnds.items():
            if h == hwnd:
                return wid
        wid = f"w{self._next_hwnd}"
        self._next_hwnd += 1
        self._hwnds[wid] = hwnd
        return wid

    def _hwnd(self, window_id: str) -> int:
        try:
            return self._hwnds[window_id]
        except KeyError:
            raise ElementNotFoundError(f"Unknown window_id: {window_id}") from None

    def _window_info(self, hwnd: int) -> WindowInfo | None:
        if not user32.IsWindowVisible(hwnd):
            return None
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        process_name = ""
        try:
            import psutil  # optional

            process_name = psutil.Process(pid.value).name()
        except Exception:
            pass
        is_active = user32.GetForegroundWindow() == hwnd
        return WindowInfo(
            window_id=self._register_hwnd(hwnd),
            title=title,
            process_name=process_name,
            rect=Rect(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
            is_active=is_active,
            is_visible=True,
        )

    def list_windows(self) -> list[WindowInfo]:
        enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)(
            lambda hwnd, _: (self._collect.append(hwnd), True)[1]
        )
        self._collect = []
        user32.EnumWindows(enum_proc, 0)
        result = []
        for hwnd in self._collect:
            info = self._window_info(hwnd)
            if info is not None:
                result.append(info)
        return result

    def get_active_window(self) -> WindowInfo | None:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        return self._window_info(hwnd)

    def get_window_info(self, window_id: str) -> WindowInfo:
        info = self._window_info(self._hwnd(window_id))
        if info is None:
            raise ElementNotFoundError(f"Window {window_id} not found or hidden")
        return info

    def activate_window(self, window_id: str) -> None:
        hwnd = self._hwnd(window_id)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)

    # --- Accessibility -----------------------------------------------------

    def _root_element(self, window_id: str):
        hwnd = self._hwnd(window_id)
        return self._get_uia().auto.ElementFromHandle(hwnd)

    def capture_tree(
        self,
        window_id: str,
        *,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> list[Element]:
        uia = self._get_uia()
        root = self._root_element(window_id)
        elements: list[Element] = []
        el_by_node: dict[int, Element] = {}
        for node, parent in _walk(uia, root, max_depth, max_elements, include_offscreen):
            props = _element_props(node, uia.mod)
            if props is None:
                continue
            el = Element(
                ref="",
                role=props["role"],
                name=props["name"],
                automation_id=props["aid"],
                enabled=props["enabled"],
                rect=props["rect"],
                parent_ref=None,
                window_id=window_id,
                identity=_identity(props["role"], props["name"], props["aid"]),
                patterns=props["patterns"],
                value=props["value"],
                states=props["states"],
                help_text=props["help_text"],
                offscreen=props["offscreen"],
            )
            elements.append(el)
            el_by_node[id(node)] = el
            if parent is not None:
                parent_el = el_by_node.get(id(parent))
                if parent_el is not None:
                    el.parent_ref = parent_el.ref
        return elements

    def _locate(self, root: Any, element: Element):
        """Find the live UIA node matching element's identity, depth-first.

        Bounded on purpose. ``_element_props`` costs several COM round-trips
        per node, so an uncapped walk over a large app (a browser, an IDE)
        can take minutes before it gives up. The caps keep a stale ref from
        turning into a hang: past them we report the element as gone, which
        is the same outcome the caller would eventually get anyway.

        The cheap ``CurrentName``/``CurrentAutomationId``/``CurrentControlType``
        pre-check runs before the expensive property extraction, so the
        common case (walking past unrelated nodes) stays cheap.
        """
        uia = self._get_uia()
        want_role, want_name, want_aid = element.identity
        stack: list[tuple[Any, int]] = [(root, 0)]
        visited = 0
        while stack:
            node, depth = stack.pop()
            visited += 1
            if visited > _LOCATE_MAX_ELEMENTS:
                break
            try:
                if (node.CurrentName or "") == want_name and (
                    node.CurrentAutomationId or ""
                ) == want_aid:
                    props = _element_props(node, uia.mod)
                    if (
                        props is not None
                        and (
                            props["role"],
                            props["name"],
                            props["aid"],
                        )
                        == element.identity
                    ):
                        return node
            except Exception:
                pass
            if depth >= _LOCATE_MAX_DEPTH:
                continue
            try:
                child = uia.walker.GetFirstChildElement(node)
            except Exception:
                continue
            if child is not None:
                stack.append((child, depth + 1))
                sib = child
                while True:
                    try:
                        sib = uia.walker.GetNextSiblingElement(sib)
                    except Exception:
                        break
                    if sib is None:
                        break
                    stack.append((sib, depth + 1))
        raise ElementNotFoundError(f"Element {element.role}/{element.name!r} no longer in tree")

    def click_element(self, element: Element) -> None:
        uia = self._get_uia()
        root = self._root_element(element.window_id)
        node = self._locate(root, element)
        # Try the most specific pattern first: Invoke (buttons), then Toggle
        # (checkboxes/radios), then SelectionItem (list/tree items). Each
        # QueryInterface can raise on a NULL pattern pointer, so guard all.
        for pid, iface in (
            (UIA_INVOKE, "IUIAutomationInvokePattern"),
            (UIA_TOGGLE, "IUIAutomationTogglePattern"),
            (UIA_SELECTION_ITEM, "IUIAutomationSelectionItemPattern"),
        ):
            try:
                pat = node.GetCurrentPattern(pid)
                if pat is None or not pat:
                    continue
                p = pat.QueryInterface(getattr(uia.mod, iface))
                if pid == UIA_INVOKE:
                    p.Invoke()
                elif pid == UIA_TOGGLE:
                    p.Toggle()
                else:
                    p.Select()
                return
            except Exception:
                continue
        r = element.rect
        self.click(r.center.x, r.center.y)

    def set_value(self, element: Element, value: str) -> None:
        uia = self._get_uia()
        root = self._root_element(element.window_id)
        node = self._locate(root, element)
        try:
            val = node.GetCurrentPattern(UIA_VALUE)
        except Exception:
            val = None
        # comtypes returns a NULL POINTER wrapper when the element does not
        # support the pattern, so check the pointer itself, not just None.
        if val is None or not val:
            raise ProviderError(f"Element {element.name!r} does not support ValuePattern")
        val.QueryInterface(uia.mod.IUIAutomationValuePattern).SetValue(value)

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
        node = self._locate(root, element)
        try:
            pat = node.GetCurrentPattern(pattern_id)
        except Exception:
            pat = None
        if pat is None or not pat:
            raise ProviderError(f"Element {element.name!r} does not support {pattern_name}")
        return uia, pat

    def toggle(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_TOGGLE, "TogglePattern")
        pat.QueryInterface(uia.mod.IUIAutomationTogglePattern).Toggle()

    def select(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_SELECTION_ITEM, "SelectionItemPattern")
        pat.QueryInterface(uia.mod.IUIAutomationSelectionItemPattern).Select()

    def get_children(self, element: Element) -> list[Element]:
        uia = self._get_uia()
        root = self._root_element(element.window_id)
        node = self._locate(root, element)
        children: list[Element] = []
        try:
            child = uia.walker.GetFirstChildElement(node)
        except Exception:
            return children
        while child is not None:
            props = _element_props(child, uia.mod)
            if props is not None:
                children.append(
                    Element(
                        ref="",
                        role=props["role"],
                        name=props["name"],
                        automation_id=props["aid"],
                        enabled=props["enabled"],
                        rect=props["rect"],
                        parent_ref=element.ref,
                        window_id=element.window_id,
                        identity=_identity(props["role"], props["name"], props["aid"]),
                        patterns=props["patterns"],
                        value=props["value"],
                        states=props["states"],
                        help_text=props["help_text"],
                        offscreen=props["offscreen"],
                    )
                )
            try:
                child = uia.walker.GetNextSiblingElement(child)
            except Exception:
                break
        return children

    def expand(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_EXPAND_COLLAPSE, "ExpandCollapsePattern")
        pat.QueryInterface(uia.mod.IUIAutomationExpandCollapsePattern).Expand()

    def collapse(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_EXPAND_COLLAPSE, "ExpandCollapsePattern")
        pat.QueryInterface(uia.mod.IUIAutomationExpandCollapsePattern).Collapse()

    # --- Vision ------------------------------------------------------------

    def screenshot(self, region: Rect | None = None) -> Screenshot:
        import mss
        import mss.tools

        # mss.mss() is deprecated as of 10.2.0 in favour of the mss.MSS class;
        # the factory shim is slated for removal, so use the class directly.
        # pyproject pins mss>=10.2 for exactly this reason.
        with mss.MSS() as sct:
            if region is None:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                shot = sct.grab(mon)
                rect = Rect(mon["left"], mon["top"], mon["width"], mon["height"])
            else:
                shot = sct.grab(region.__dict__)
                rect = region
            png = mss.tools.to_png(shot.rgb or b"", shot.size)
            if png is None:
                raise ProviderError("screenshot encoding failed")
        return Screenshot(png_bytes=png, rect=rect)

    # --- Input -------------------------------------------------------------

    def click(self, x: int, y: int, *, button: str = "left") -> None:
        # PostMessage targets one window instead of hijacking the global
        # cursor, so the user's mouse/keyboard stay free. Coordinates are
        # window-relative in lParam; the caller passes screen coords.
        # Caveat: HWND-less UIA elements (UWP/WPF) may drop the message,
        # so this is best-effort; callers needing guaranteed delivery
        # should use the UIA pattern path (click_element) instead.
        hwnd = _hwnd_at(x, y)
        if hwnd:
            _post_click(hwnd, x, y, button)
            return
        down, up = MOUSE_BUTTONS[button]
        ax, ay = _to_absolute(Point(x, y))
        _send(
            [
                _mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay),
                _mouse_input(down, ax, ay),
                _mouse_input(up, ax, ay),
            ]
        )

    def double_click(self, x: int, y: int) -> None:
        hwnd = _hwnd_at(x, y)
        if hwnd:
            ox, oy = _client_origin(hwnd)
            lx, ly = x - ox, y - oy
            lparam = (ly << 16) | (lx & 0xFFFF)
            user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lparam)
            user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
            user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
            user32.PostMessageW(hwnd, WM_LBUTTONDBLCLK, MK_LBUTTON, lparam)
            user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
            return
        self.click(x, y)
        self.click(x, y)

    def right_click(self, x: int, y: int) -> None:
        self.click(x, y, button="right")

    def hotkey(self, *keys: str) -> None:
        # press_key already parses "ctrl+s"; joining keeps one code path for
        # modifier ordering and release order.
        if not keys:
            raise ProviderError("hotkey() requires at least one key")
        self.press_key("+".join(keys))

    def drag(self, start: Point, end: Point, *, button: str = "left") -> None:
        hwnd = _hwnd_at(start.x, start.y)
        if hwnd:
            pdown, pup, mk = POSTED_BUTTONS[button]
            ox, oy = _client_origin(hwnd)
            sx, sy = start.x - ox, start.y - oy
            ex, ey = end.x - ox, end.y - oy
            user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, (sy << 16) | (sx & 0xFFFF))
            user32.PostMessageW(hwnd, pdown, mk, (sy << 16) | (sx & 0xFFFF))
            time.sleep(0.05)
            steps = max(abs(ex - sx), abs(ey - sy))
            for i in range(1, steps + 1):
                ix = sx + (ex - sx) * i // steps
                iy = sy + (ey - sy) * i // steps
                user32.PostMessageW(hwnd, WM_MOUSEMOVE, mk, (iy << 16) | (ix & 0xFFFF))
                time.sleep(0.01)
            user32.PostMessageW(hwnd, WM_MOUSEMOVE, mk, (ey << 16) | (ex & 0xFFFF))
            user32.PostMessageW(hwnd, pup, 0, (ey << 16) | (ex & 0xFFFF))
            return
        down, up = MOUSE_BUTTONS[button]
        ax, ay = _to_absolute(start)
        _send(
            [
                _mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay),
                _mouse_input(down, ax, ay),
            ]
        )
        time.sleep(0.05)
        ex, ey = _to_absolute(end)
        _send(
            [
                _mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ex, ey),
                _mouse_input(up, ex, ey),
            ]
        )

    def type_text(self, text: str) -> None:
        inputs: list[_INPUT] = []
        for ch in text:
            inputs.append(_unicode_input(ch, up=False))
            inputs.append(_unicode_input(ch, up=True))
        for i in range(0, len(inputs), 50):
            _send(inputs[i : i + 50])

    def press_key(self, key: str) -> None:
        parts = key.lower().split("+")
        inputs: list[_INPUT] = []
        for p in parts:
            vk = VK.get(p)
            if vk is None:
                raise ProviderError(f"Unknown key: {p!r}")
            inputs.append(_key_input(vk))
        for p in reversed(parts):
            inputs.append(_key_input(VK[p], up=True))
        _send(inputs)

    def scroll(self, x: int, y: int, *, dx: int = 0, dy: int = 0) -> None:
        # WM_MOUSEWHEEL/HWHEEL: delta in HIWORD(wParam), screen coords in lParam.
        # PostMessage keeps the physical cursor still (SendInput's MOVE would move it).
        hwnd = _hwnd_at(x, y)
        if hwnd:
            lparam = (y << 16) | (x & 0xFFFF)
            if dy:
                wparam = ((dy * 120) & 0xFFFF) << 16
                user32.PostMessageW(hwnd, WM_MOUSEWHEEL, wparam, lparam)
            if dx:
                wparam = ((dx * 120) & 0xFFFF) << 16
                user32.PostMessageW(hwnd, WM_MOUSEHWHEEL, wparam, lparam)
            return
        ax, ay = _to_absolute(Point(x, y))
        inputs = [_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay)]
        if dy:
            inputs.append(_mouse_input(MOUSEEVENTF_WHEEL, data=dy * 120))
        if dx:
            inputs.append(_mouse_input(MOUSEEVENTF_HWHEEL, data=dx * 120))
        _send(inputs)
