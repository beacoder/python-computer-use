from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wt
import io
import os
import re
import tempfile
import time
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from PIL import Image

from python_computer_use.core.keys import EXTENDED_VKS, VK, parse_chord, utf16_units
from python_computer_use.core.monitors import input_axis, pack_point
from python_computer_use.core.types import (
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

user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]

# --- DPI awareness must be set before any UIA/GDI call ----------------------

_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
# DPI_AWARENESS enum (winuser.h).  GetAwarenessFromDpiAwarenessContext maps
# both PER_MONITOR_AWARE and PER_MONITOR_AWARE_V2 contexts to this value.
_DPI_AWARENESS_PER_MONITOR = 2

user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int


def _thread_dpi_awareness() -> int:
    """Effective DPI awareness of the calling thread (DPI_AWARENESS enum).

    GetThreadDpiAwarenessContext/GetAwarenessFromDpiAwarenessContext
    (Win10 1607+) read the effective context directly, so they reflect
    whichever API or manifest set it, and unlike a GetSystemMetrics vs
    EnumDisplaySettings comparison they do not depend on the
    SDK-generation-dependent DEVMODEW layout.  Returns -1 when the APIs
    are unavailable (Windows < 10 1607).
    """
    try:
        ctx = user32.GetThreadDpiAwarenessContext()
        if ctx:
            return int(user32.GetAwarenessFromDpiAwarenessContext(ctx))
    except Exception:
        pass
    return -1


def _verify_dpi_awareness() -> None:
    """Raise if Windows still virtualises coordinates (awareness not set).

    Coordinates are physical pixels on every monitor only when the
    effective awareness is PER_MONITOR_AWARE (which covers V2); UNAWARE or
    SYSTEM_AWARE makes GetSystemMetrics/SendInput/mss disagree whenever
    scaling is not 100%, so the provider refuses to start instead of
    silently mis-clicking.  On Windows older than 10 1607 the context APIs
    are unavailable; there the fallback chain below guarantees at least
    SYSTEM_AWARE, whose GDI metrics are not virtualised, so the check is
    skipped.
    """
    awareness = _thread_dpi_awareness()
    if awareness not in (-1, _DPI_AWARENESS_PER_MONITOR):
        raise ProviderError(
            f"per-monitor DPI awareness could not be enabled: effective awareness "
            f"level is {awareness} (0=unaware, 1=system). Launch the host process "
            "with DPI awareness enabled (e.g. a PerMonitorV2 manifest) before "
            "importing this provider."
        )


def _ensure_dpi_awareness() -> None:
    """Make the process Per-Monitor-V2 DPI aware, verifying the result.

    These APIs report failure through a FALSE return / non-S_OK HRESULT
    rather than a raised exception (e.g. ERROR_ACCESS_DENIED when a manifest
    or the host process already fixed the awareness), so every attempt is
    checked explicitly; if all of them are refused, verification below has
    the final say on whether the preset awareness is good enough.
    """
    if user32.SetProcessDpiAwarenessContext(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
        return
    with contextlib.suppress(Exception):
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) == 0:  # S_OK; E_ACCESSDENIED -> fall through
            return
    if user32.SetProcessDPIAware():
        return
    _verify_dpi_awareness()


_ensure_dpi_awareness()
_verify_dpi_awareness()

# --- Window focus APIs -------------------------------------------------------

# Explicit prototypes: without a restype, ctypes defaults to c_int and
# truncates 64-bit HWND values (silently breaking focus comparisons on
# 64-bit Windows).
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.AttachThreadInput.restype = wt.BOOL
user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
user32.AllowSetForegroundWindow.restype = wt.BOOL
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.BringWindowToTop.restype = wt.BOOL
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
user32.GetWindow.restype = wt.HWND
GW_OWNER = 4
user32.ShowWindow.restype = wt.BOOL
kernel32.GetCurrentThreadId.restype = wt.DWORD

ASFW_ANY = 0xFFFFFFFF

# --- SendInput structures ----------------------------------------------------

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN = 0x0001, 0x0002
MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTDOWN = 0x0004, 0x0008
MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_WHEEL = 0x0010, 0x0800
MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_MIDDLEDOWN = 0x8000, 0x0020
MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_HWHEEL = 0x0040, 0x0100
MOUSEEVENTF_VIRTUALDESK = 0x4000
# Without VIRTUALDESK, absolute coordinates map to the primary monitor only.
MOUSEEVENTF_ABSMOVE = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004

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
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
    inp.union.ki = _KEYBDINPUT(vk, 0, flags, 0, None)
    return inp


def _unicode_input(unit: int, up: bool = False) -> _INPUT:
    inp = _INPUT(type=INPUT_KEYBOARD)
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
    inp.union.ki = _KEYBDINPUT(0, unit, flags, 0, None)
    return inp


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _virtual_screen() -> Rect:
    return Rect(
        user32.GetSystemMetrics(76),  # SM_XVIRTUALSCREEN
        user32.GetSystemMetrics(77),  # SM_YVIRTUALSCREEN
        user32.GetSystemMetrics(78),  # SM_CXVIRTUALSCREEN
        user32.GetSystemMetrics(79),  # SM_CYVIRTUALSCREEN,
    )


def _to_absolute(p: Point) -> tuple[int, int]:
    """Map virtual-desktop coords to SendInput's 0..65535 space (use with ABSMOVE)."""
    vs = _virtual_screen()
    return input_axis(p.x, vs.left, vs.width), input_axis(p.y, vs.top, vs.height)


def _client_origin(hwnd: int) -> tuple[int, int]:
    """Screen-space origin of the window's client area (excludes title bar/borders).

    PostMessage mouse messages expect client-relative coordinates in lParam;
    using GetWindowRect would offset every click by the title-bar height.
    """
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y


# Typed: the default c_int restype truncates 64-bit HWNDs.
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.WindowFromPoint.restype = wt.HWND
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.ClientToScreen.restype = wt.BOOL


def _hwnd_at(x: int, y: int) -> int:
    pt = wt.POINT(x, y)
    return user32.WindowFromPoint(pt)


# --- Monitors / window placement --------------------------------------------

MONITORINFOF_PRIMARY = 1
SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
SW_RESTORE, SW_MAXIMIZE = 9, 3

user32.EnumDisplayMonitors.restype = wt.BOOL  # type: ignore[attr-defined]
user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
user32.GetMonitorInfoW.restype = wt.BOOL
user32.SetWindowPos.argtypes = [
    wt.HWND,
    wt.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wt.UINT,
]
user32.SetWindowPos.restype = wt.BOOL
user32.IsZoomed.argtypes = [wt.HWND]
user32.IsZoomed.restype = wt.BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetParent.argtypes = [wt.HWND]
user32.GetParent.restype = wt.HWND
# Explicit HWND prototypes: without argtypes ctypes would pass the handle as a
# 32-bit int and truncate it on 64-bit Windows.
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
        ("szDevice", wt.WCHAR * 32),
    ]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wt.UINT),
        ("flags", wt.UINT),
        ("showCmd", wt.UINT),
        ("ptMinPosition", wt.POINT),
        ("ptMaxPosition", wt.POINT),
        ("rcNormalPosition", wt.RECT),
    ]


GWL_EXSTYLE, WS_EX_TOOLWINDOW = -20, 0x00000080
MONITOR_DEFAULTTONEAREST = 2
user32.GetWindowPlacement.argtypes = [wt.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
user32.GetWindowPlacement.restype = wt.BOOL
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wt.LONG
user32.MonitorFromRect.argtypes = [ctypes.POINTER(wt.RECT), wt.DWORD]
user32.MonitorFromRect.restype = wt.HMONITOR


def _normal_rect(hwnd: int) -> Rect | None:
    """The window's restored rect in screen coordinates, or None on failure.

    rcNormalPosition is in workspace coordinates (offset by a left/top taskbar)
    unless the window is a tool window.
    """
    wp = _WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
    if not user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
        return None
    r = wp.rcNormalPosition
    left, top = r.left, r.top
    if not user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
        hmon = user32.MonitorFromRect(ctypes.byref(r), MONITOR_DEFAULTTONEAREST)
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            left += info.rcWork.left - info.rcMonitor.left
            top += info.rcWork.top - info.rcMonitor.top
    width, height = r.right - r.left, r.bottom - r.top
    if width <= 0 or height <= 0:
        return None
    return Rect(left, top, width, height)


def _enum_monitors() -> list[Monitor]:
    """Physical monitors, primary first, in virtual-desktop coordinates.

    The process is Per-Monitor-V2 aware (enforced at import), so
    EnumDisplayMonitors reports physical pixels and the rects line up with
    screenshots and window rects without any scaling.
    """
    monitors: list[Monitor] = []

    def _cb(hmon: Any, _hdc: Any, _rc: Any, _data: Any) -> bool:
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            monitors.append(
                Monitor(
                    Rect(r.left, r.top, r.right - r.left, r.bottom - r.top),
                    bool(info.dwFlags & MONITORINFOF_PRIMARY),
                    info.szDevice,
                )
            )
        return True

    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)(_cb)
    if not user32.EnumDisplayMonitors(None, None, proc, 0):
        raise ProviderError(
            f"EnumDisplayMonitors failed (error {ctypes.get_last_error()})"  # type: ignore[attr-defined]
        )
    monitors.sort(key=lambda m: (not m.is_primary, m.rect.left, m.rect.top))
    return monitors


# Window classes that mean "this is the terminal / IDE the user is watching".
_TERMINAL_CLASSES = (
    "ConsoleWindowClass",  # conhost-hosted console
    "CASCADIA_HOSTING_WINDOW_CLASS",  # Windows Terminal
    "mintty",  # Git Bash / Cygwin
    "PuTTY",
    "VirtualConsoleClass",
)
# Process names accepted as "the terminal" when the ancestry walk breaks: a
# launcher / wrapper that exited leaves the ppid chain pointing at a dead pid,
# so the terminal window can no longer be reached from this process. The
# foreground window is used instead — but only when it is really a terminal or
# IDE host, else the controlled app itself would be mistaken for the terminal.
_TERMINAL_HOSTS = frozenset(
    {
        "windowsterminal.exe",
        "windowsterminalpreview.exe",
        "openconsole.exe",
        "conhost.exe",
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "bash.exe",
        "mintty.exe",
        "wt.exe",
        "code.exe",
        "code - insiders.exe",
        "cursor.exe",
        "wezterm-gui.exe",
        "alacritty.exe",
        "hyper.exe",
        "tabby.exe",
        "putty.exe",
    }
)
_ANCESTOR_LIMIT = 12


def _process_name(pid: int) -> str:
    try:
        import psutil

        return psutil.Process(pid).name()
    except Exception:
        return ""


def _ancestor_pids() -> list[int]:
    """This process and its ancestors, nearest first ([] when unknowable).

    The MCP server is spawned by the client, which is spawned by the terminal:
    the terminal is therefore an ancestor process, and its window is the one
    the user is looking at while the automation runs.
    """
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


user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL


def _window_pid(hwnd: int) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    if user32.GetClassNameW(hwnd, buf, 256):
        return buf.value
    return ""


def _has_area(hwnd: int) -> bool:
    """True for a visible window with a real (non-zero) on-screen rect."""
    if not user32.IsWindowVisible(hwnd):
        return False
    r = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return False
    return r.right > r.left and r.bottom > r.top


def _console_host_window() -> int | None:
    """The terminal window of THIS process's console, when it has one.

    Most direct route: ``GetConsoleWindow`` returns the console window the
    host gave us. That is the visible terminal window for a classic conhost
    session; under Windows Terminal it is a zero-sized ``PseudoConsoleWindow``
    whose owner/parent chain leads to the hosting window (one per tab), which
    is the window the user actually sees.
    """
    kernel32.GetConsoleWindow.restype = wt.HWND
    hwnd = kernel32.GetConsoleWindow()
    if not hwnd:
        return None
    if _has_area(hwnd):
        return hwnd
    current = hwnd
    for _ in range(4):
        owner = user32.GetWindow(current, GW_OWNER) or user32.GetParent(current)
        if not owner or owner == current:
            return None
        if _has_area(owner):
            return owner
        current = owner
    return None


# Typed: an untyped call rejects LPARAMs above 2**31 (e.g. negative packed y).
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.VkKeyScanW.restype = ctypes.c_short  # type: ignore[attr-defined]


def _post(hwnd: int, msg: int, wparam: int, lparam: int) -> None:
    """PostMessageW that raises on rejection.

    PostMessageW returns FALSE when the message queue is full or the window
    is gone; ignoring it would report a click as successful when Windows
    dropped it.
    """
    if not user32.PostMessageW(hwnd, msg, wparam, lparam):
        raise ProviderError(f"PostMessageW 0x{msg:04X} to hwnd {hwnd} rejected")


def _post_click(hwnd: int, x: int, y: int, button: str) -> None:
    ox, oy = _client_origin(hwnd)
    lx, ly = x - ox, y - oy
    lparam = pack_point(lx, ly)
    pdown, pup, mk = POSTED_BUTTONS[button]
    _post(hwnd, WM_MOUSEMOVE, 0, lparam)
    _post(hwnd, pdown, mk, lparam)
    _post(hwnd, pup, 0, lparam)


MOUSE_METHODS = ("input", "message")


def _use_messages(method: str) -> bool:
    """True for "message" (PostMessage), False for "input" (SendInput)."""
    if method not in MOUSE_METHODS:
        raise ProviderError(f"unknown mouse method {method!r} (input|message)")
    return method == "message"


GA_ROOT = 2
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND


def _root_window(hwnd: int | None) -> int | None:
    return user32.GetAncestor(hwnd, GA_ROOT) if hwnd else None


def _owned_by(hwnd: int | None, target: int) -> bool:
    """True when *hwnd* is *target* or a window it owns (a dialog, a popup)."""
    for _ in range(8):
        if not hwnd:
            return False
        if hwnd == target:
            return True
        hwnd = user32.GetWindow(hwnd, GW_OWNER)
    return False


def _hwnd_or_raise(x: int, y: int) -> int:
    hwnd = _hwnd_at(x, y)
    if not hwnd:
        raise ProviderError(f"no window at ({x}, {y}) to post mouse messages to")
    return hwnd


def _input_click(p: Point, button: str, count: int) -> None:
    """Real mouse click(s) via SendInput: works for apps that ignore posted messages."""
    down, up = MOUSE_BUTTONS[button]
    _send(
        [_mouse_input(MOUSEEVENTF_ABSMOVE, *_to_absolute(p))]
        + [_mouse_input(flag) for _ in range(count) for flag in (down, up)]
    )


# --- UIA ---------------------------------------------------------------------

# UIA_*ControlTypeId values, verified against comtypes' generated
# UIAutomationClient module (they are consecutive: Button = 50000, Edit =
# 50004, ListItem = 50007, Text = 50020, Document = 50030, ...).  A table
# that is off by a few entries silently renames every role an agent filters
# on: Chrome's <textarea>/<input> are control type Edit (50004).
UIA_WINDOW = 50032
UIA_CONTROL_TYPE_NAMES = {
    50000: "button",
    50001: "calendar",
    50002: "checkbox",
    50003: "combobox",
    50004: "edit",
    50005: "hyperlink",
    50006: "image",
    50007: "listitem",
    50008: "list",
    50009: "menu",
    50010: "menubar",
    50011: "menuitem",
    50012: "progressbar",
    50013: "radiobutton",
    50014: "scrollbar",
    50015: "slider",
    50016: "spinner",
    50017: "statusbar",
    50018: "tab",
    50019: "tabitem",
    50020: "text",
    50021: "toolbar",
    50022: "tooltip",
    50023: "tree",
    50024: "treeitem",
    50025: "custom",
    50026: "group",
    50027: "thumb",
    50028: "datagrid",
    50029: "dataitem",
    50030: "document",
    50031: "splitbutton",
    50032: "window",
    50033: "pane",
    50034: "header",
    50035: "headeritem",
    50036: "table",
    50037: "titlebar",
    50038: "separator",
    50039: "semanticzoom",
    50040: "appbar",
}

UIA_INVOKE, UIA_VALUE = 10000, 10002
UIA_TOGGLE, UIA_SELECTION_ITEM, UIA_EXPAND_COLLAPSE = 10015, 10010, 10005
UIA_SCROLL_ITEM = 10017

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
    # IUIAutomationCacheRequest: lets UIA ship all properties/patterns for a
    # node in the same cross-process call that fetches the node, instead of
    # one round-trip per property.  None disables caching (fallback path).
    cache: Any = None
    # Small requests for node-cache checks: identity + rect, and RuntimeId only.
    probe: Any = None
    rid_probe: Any = None
    # Focus queries: identity + RuntimeId + value pattern for the focused
    # element, RuntimeId + ControlType per parent step of focus_contains.
    focus: Any = None
    parent_probe: Any = None


# UIA property ids fetched by the cache request (see _build_cache_request).
_CACHED_PROPERTY_IDS = (
    30000,  # RuntimeId
    30001,  # BoundingRectangle
    30003,  # ControlType
    30005,  # Name
    30010,  # IsEnabled
    30011,  # AutomationId
    30013,  # HelpText
    30022,  # IsOffscreen
    30045,  # Value.Value
    30070,  # ExpandCollapse.ExpandCollapseState
    30079,  # SelectionItem.IsSelected
    30086,  # Toggle.ToggleState
)

# Wall-clock budgets.  Large apps (Chrome) can have tens of thousands of UIA
# nodes; a walk that outlives the MCP tool timeout surfaces as an opaque
# "Error executing tool".  Stopping early and reporting ``truncated`` is
# strictly more useful.
_TREE_TIMEOUT_S = 20.0
# Healthy UIA FindAll finishes in ms; past 5s the tree is pathological, fail fast.
_LOCATE_TIMEOUT_S = 5.0
# Bounded LRU of live COM nodes by (window, RuntimeId): re-locating a
# cached control skips FindAll/walk; evicted on overflow or failed validation.
_NODE_CACHE_MAX = 2048
# Pause after the Enter sent between typed lines (see type_text): gives
# autocomplete / list-continuation handlers time to settle.
_TYPE_LINE_DELAY_S = 0.02
# Max intermediate moves per PostMessage drag.
_DRAG_MAX_STEPS = 25


def _build_cache_request(auto: Any) -> Any:
    """Cache request covering everything ``_element_props`` reads.

    Returns None if the platform refuses (caller falls back to live reads).
    """
    try:
        cr = auto.CreateCacheRequest()
        for pid in _CACHED_PROPERTY_IDS:
            cr.AddProperty(pid)
        for pid in PATTERN_NAMES:
            cr.AddPattern(pid)
        return cr
    except Exception:
        return None


def _stale_copy(src: str, dst: str) -> bool:
    """True when *dst* is missing or differs from *src* (e.g. after a Windows update)."""
    try:
        a, b = os.stat(src), os.stat(dst)
    except FileNotFoundError:
        return True
    return a.st_size != b.st_size or int(a.st_mtime) != int(b.st_mtime)


def _small_request(
    auto: Any, property_ids: tuple[int, ...], pattern_ids: tuple[int, ...] = ()
) -> Any:
    """Cache request for just *property_ids* and *pattern_ids*; None if refused."""
    try:
        cr = auto.CreateCacheRequest()
        for pid in property_ids:
            cr.AddProperty(pid)
        for pid in pattern_ids:
            cr.AddPattern(pid)
        return cr
    except Exception:
        return None


def _get_uia() -> _Uia:
    # comtypes generates the wrapper from the type library, read from a temp
    # copy of the DLL (refreshed when the system one changes).
    import shutil

    import comtypes.client  # type: ignore[import]

    src = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "UIAutomationCore.dll")
    dst = os.path.join(tempfile.gettempdir(), "UIAutomationCore.dll")
    if _stale_copy(src, dst):
        # Copy then rename: another process may be reading the old copy.
        tmp = f"{dst}.{os.getpid()}.tmp"
        shutil.copy2(src, tmp)
        try:
            os.replace(tmp, dst)
        except OSError:
            os.remove(tmp)  # dst is in use; keep the existing copy this time
    # A full path: no os.chdir, which would change the whole process's cwd.
    mod = comtypes.client.GetModule(dst)
    auto = comtypes.client.CreateObject(mod.CUIAutomation, interface=mod.IUIAutomation)
    return _Uia(
        mod=mod,
        auto=auto,
        walker=auto.ControlViewWalker,
        cache=_build_cache_request(auto),
        probe=_small_request(auto, (30000, 30001, 30003, 30005, 30011)),
        rid_probe=_small_request(auto, (30000,)),
        # RuntimeId, ControlType, Name, AutomationId, Value.Value (+ value pattern).
        focus=_small_request(auto, (30000, 30003, 30005, 30011, 30045), (10002,)),
        parent_probe=_small_request(auto, (30000, 30003)),
    )


def _first_child(uia: _Uia, node: Any) -> Any:
    if uia.cache is not None:
        return uia.walker.GetFirstChildElementBuildCache(node, uia.cache)
    return uia.walker.GetFirstChildElement(node)


def _next_sibling(uia: _Uia, node: Any) -> Any:
    if uia.cache is not None:
        return uia.walker.GetNextSiblingElementBuildCache(node, uia.cache)
    return uia.walker.GetNextSiblingElement(node)


def _cached_root(uia: _Uia, root: Any) -> tuple[Any, bool]:
    """Return (root, is_cached); root is upgraded to carry cached data."""
    if uia.cache is not None:
        try:
            return root.BuildUpdatedCache(uia.cache), True
        except Exception:
            pass
    return root, False


_LABELED_BY_ROLES = frozenset(
    {"edit", "combobox", "checkbox", "radiobutton", "slider", "spinner", "list", "document"}
)
_ROLE_IDS = {v: k for k, v in UIA_CONTROL_TYPE_NAMES.items()}
_TREE_SCOPE_SUBTREE = 7  # element + all descendants
_UIA_CONTROL_TYPE, _UIA_NAME, _UIA_AUTOMATION_ID, _UIA_IS_OFFSCREEN = 30003, 30005, 30011, 30022


def _search_condition(
    uia: _Uia,
    role: str | None,
    name: str | None,
    aid: str | None,
    include_offscreen: bool,
    use_name: bool = True,
) -> tuple[Any, bool, bool]:
    """UIA condition for an in-app search.

    Returns (condition, or None if nothing can match; name_in_condition;
    aid_in_condition). The caller filters what is not in the condition.
    Name goes in only for roles whose reported name is the raw UIA Name (for
    the others it may come from LabeledBy) and only with a cache request,
    since uncached props apply LabeledBy to every role. Empty strings stay
    out: a provider may report a missing property as empty rather than "".
    """
    auto = uia.auto
    conds = [auto.ControlViewCondition]
    if role is not None:
        ctype = _ROLE_IDS.get(role)
        if ctype is None and role.startswith("control_") and role[8:].isdigit():
            ctype = int(role[8:])
        if ctype is None:
            return None, False, False
        conds.append(auto.CreatePropertyCondition(_UIA_CONTROL_TYPE, ctype))
    aid_in = bool(aid)
    if aid_in:
        conds.append(auto.CreatePropertyCondition(_UIA_AUTOMATION_ID, aid))
    name_in = (
        use_name
        and bool(name)
        and role is not None
        and role not in _LABELED_BY_ROLES
        and uia.cache is not None
    )
    if name_in:
        conds.append(auto.CreatePropertyCondition(_UIA_NAME, name))
    if not include_offscreen:
        conds.append(auto.CreatePropertyCondition(_UIA_IS_OFFSCREEN, False))
    cond = conds[0]
    for c in conds[1:]:
        cond = auto.CreateAndCondition(cond, c)
    return cond, name_in, aid_in


def _find_all(uia: _Uia, root: Any, cond: Any) -> tuple[list[Any], bool]:
    """Run FindAll inside the target process; returns (nodes, cached)."""
    arr, cached = None, False
    if uia.cache is not None:
        with contextlib.suppress(Exception):
            arr, cached = root.FindAllBuildCache(_TREE_SCOPE_SUBTREE, cond, uia.cache), True
    if arr is None:
        arr, cached = root.FindAll(_TREE_SCOPE_SUBTREE, cond), False
    return [arr.GetElement(i) for i in range(arr.Length)] if arr else [], cached


def _to_element(props: dict[str, Any], window_id: str, parent_ref: str | None = None) -> Element:
    return Element(
        ref="",
        role=props["role"],
        name=props["name"],
        automation_id=props["aid"],
        enabled=props["enabled"],
        rect=props["rect"],
        parent_ref=parent_ref,
        window_id=window_id,
        identity=_identity(props["role"], props["name"], props["aid"]),
        runtime_id=props["runtime_id"],
        patterns=props["patterns"],
        value=props["value"],
        states=props["states"],
        help_text=props["help_text"],
        offscreen=props["offscreen"],
    )


def _pat_prop(pat: Any, name: str, cached: bool) -> Any:
    """Read a pattern property, preferring the cache when requested.

    Falls back to the live ``Current*`` accessor (and finally the bare name)
    because a pattern's properties are only cached if the matching property
    id was added to the request.
    """
    if cached:
        with contextlib.suppress(Exception):
            return getattr(pat, "Cached" + name)
    try:
        return getattr(pat, "Current" + name)
    except AttributeError:
        return getattr(pat, name)


def _element_props(el: Any, mod: Any, cached: bool = False) -> dict[str, Any] | None:
    # ``cached=True`` reads the Cached* accessors, which are served from the
    # element's local cache (populated by a CacheRequest) with no COM
    # round-trip to the target process.  Only valid for elements obtained
    # via *BuildCache calls.
    pre = "Cached" if cached else "Current"
    # UIA nodes go stale mid-walk (windows open/close, controls detach);
    # property access on a dead node raises "NULL COM pointer access".
    # Skip such nodes rather than failing the whole capture.
    try:
        ctype = getattr(el, pre + "ControlType")
        role = UIA_CONTROL_TYPE_NAMES.get(ctype, f"control_{ctype}")
        name = getattr(el, pre + "Name") or ""
        aid = getattr(el, pre + "AutomationId") or ""
        enabled = bool(getattr(el, pre + "IsEnabled"))
        r = getattr(el, pre + "BoundingRectangle")
    except Exception:
        return None
    rect = Rect(int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
    offscreen = bool(getattr(el, pre + "IsOffscreen"))
    # Empty names are common (icons, unlabeled controls); LabeledBy gives the
    # associated label text, which is what a human would read.
    if not name and (not cached or role in _LABELED_BY_ROLES):
        with contextlib.suppress(Exception):
            name = el.CurrentLabeledBy.CurrentName or ""
    patterns: list[str] = []
    states: list[str] = []
    value: str | None = None
    help_text = ""
    for pid, pname in PATTERN_NAMES.items():
        try:
            pat = el.GetCachedPattern(pid) if cached else el.GetCurrentPattern(pid)
        except Exception:
            continue
        if pat is None or not pat:
            continue
        patterns.append(pname)
        try:
            if pname == "value":
                p = pat.QueryInterface(mod.IUIAutomationValuePattern)
                value = _pat_prop(p, "Value", cached) or ""
            elif pname == "toggle":
                p = pat.QueryInterface(mod.IUIAutomationTogglePattern)
                st = _pat_prop(p, "ToggleState", cached)
                states.append(
                    {0: "unchecked", 1: "checked", 2: "indeterminate"}.get(int(st), "unknown")
                )
            elif pname == "selection_item":
                p = pat.QueryInterface(mod.IUIAutomationSelectionItemPattern)
                if bool(_pat_prop(p, "IsSelected", cached)):
                    states.append("selected")
            elif pname == "expand_collapse":
                p = pat.QueryInterface(mod.IUIAutomationExpandCollapsePattern)
                st = _pat_prop(p, "ExpandCollapseState", cached)
                # leafnode (2) carries no actionable info; only report real states.
                if int(st) in (0, 1):
                    states.append({0: "collapsed", 1: "expanded"}[int(st)])
        except Exception:
            pass
    with contextlib.suppress(Exception):
        help_text = getattr(el, pre + "HelpText") or ""
    runtime_id: tuple[int, ...] = ()
    with contextlib.suppress(Exception):
        rid = el.GetCachedPropertyValue(30000) if cached else el.GetRuntimeId()
        runtime_id = tuple(int(v) for v in rid)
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
        "runtime_id": runtime_id,
    }


def _identity(role: str, name: str, aid: str) -> tuple[str, str, str]:
    return (role, name, aid)


def _walk(
    uia: _Uia,
    root,
    max_depth: int,
    max_elements: int,
    include_offscreen: bool,
    truncated: list[bool],
    cached: bool = False,
    deadline: float | None = None,
) -> Iterator[tuple[object, object | None]]:
    """Yield (uia_element, parent_element) in control view, depth-first.

    Sets ``truncated[0]`` when the walk stopped at ``max_elements``,
    ``max_depth`` or the wall-clock ``deadline`` (a ``time.monotonic()``
    value) with nodes still remaining, so the caller can report a partial
    tree instead of presenting it as complete.  ``cached=True`` means
    ``root`` carries a UIA cache and children are fetched with it.
    """
    pre = "Cached" if cached else "Current"

    def visible(n: Any) -> bool:
        if include_offscreen:
            return True
        try:
            if bool(getattr(n, pre + "IsOffscreen")):
                return False
            r = getattr(n, pre + "BoundingRectangle")
            if r.right - r.left <= 0 or r.bottom - r.top <= 0:
                return False
        except Exception:
            pass
        return True

    # The last field marks entries already visibility-checked at collection.
    stack: list[tuple[Any, Any, int, bool]] = [(root, None, 0, False)]
    count = 0
    while stack:
        node, parent, depth, checked = stack.pop()
        if count >= max_elements or (deadline is not None and time.monotonic() > deadline):
            truncated[0] = True
            return
        if not checked and not visible(node):
            continue
        count += 1
        yield node, parent
        if depth >= max_depth:
            # Depth cap hit: only report truncation if this node actually
            # has children we refused to descend into.
            try:
                if uia.walker.GetFirstChildElement(node) is not None:
                    truncated[0] = True
            except Exception:
                pass
            continue
        try:
            child = _first_child(uia, node) if cached else uia.walker.GetFirstChildElement(node)
        except Exception:
            continue
        if child is None:
            continue
        # Cap siblings at the remaining budget. Children are visited before
        # the stack, so counting the stack would starve deeper levels.
        children: list[Any] = []
        sib = child
        while True:
            if visible(sib):
                if len(children) >= max_elements - count:
                    truncated[0] = True
                    break
                children.append(sib)
            if deadline is not None and time.monotonic() > deadline:
                truncated[0] = True
                break
            try:
                sib = _next_sibling(uia, sib) if cached else uia.walker.GetNextSiblingElement(sib)
            except Exception:
                break
            if sib is None:
                break
        # push children in reverse so leftmost is processed first
        for c in reversed(children):
            stack.append((c, node, depth + 1, True))


# --- Provider ------------------------------------------------------------------


class WindowsProvider(DesktopProvider):
    def __init__(self) -> None:
        self._uia = None
        # window_id -> (hwnd, pid); HWNDs are reused, so the pid guards the id.
        self._hwnds: dict[str, tuple[int, int]] = {}
        self._ids: dict[int, str] = {}
        # window_id -> process name: fixed for the (hwnd, pid) the id stands for.
        self._names: dict[str, str] = {}
        self._next_hwnd = 1
        self._node_cache: OrderedDict[tuple[str, tuple[int, ...]], Any] = OrderedDict()

    def _cache_node(self, node: Any, element: Element) -> None:
        """Remember a live COM node under (window, RuntimeId) — bounded LRU."""
        if not element.runtime_id:
            return
        key = (element.window_id, element.runtime_id)
        self._node_cache[key] = node
        self._node_cache.move_to_end(key)
        while len(self._node_cache) > _NODE_CACHE_MAX:
            self._node_cache.popitem(last=False)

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
        self._names.pop(window_id, None)
        if self._ids.get(hwnd) == window_id:
            del self._ids[hwnd]
        for key in [k for k in self._node_cache if k[0] == window_id]:
            del self._node_cache[key]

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
        process_name = self._names.get(window_id)
        if process_name is None:
            process_name = _process_name(self._hwnds[window_id][1])
            if process_name:  # "" = lookup failed (exiting, access denied): retry next time
                self._names[window_id] = process_name
        is_active = user32.GetForegroundWindow() == hwnd
        return WindowInfo(
            window_id=window_id,
            title=title,
            process_name=process_name,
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
        ancestors = _ancestor_pids()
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
            if _process_name(pid.value).lower() in _TERMINAL_HOSTS:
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
        elements: list[Element] = []
        el_by_node: dict[int, Element] = {}
        truncated: list[bool] = [False]
        deadline = time.monotonic() + _TREE_TIMEOUT_S
        for node, parent in _walk(
            uia, root, max_depth, max_elements, include_offscreen, truncated, cached, deadline
        ):
            props = _element_props(node, uia.mod, cached)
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
                runtime_id=props["runtime_id"],
                patterns=props["patterns"],
                value=props["value"],
                states=props["states"],
                help_text=props["help_text"],
                offscreen=props["offscreen"],
            )
            elements.append(el)
            el_by_node[id(node)] = el
            self._cache_node(node, el)
            if parent is not None:
                # Refs don't exist yet (StateManager assigns them after the
                # walk), so link the parent object directly; new_snapshot
                # resolves _parent into parent_ref in a second pass.
                parent_el = el_by_node.get(id(parent))
                if parent_el is not None:
                    el._parent = parent_el
        return TreeCapture(elements=elements, truncated=truncated[0])

    def _locate(self, root: Any, element: Element, *, for_action: bool = False):
        """Re-locate *element*: cached COM node, else in-app FindAll, else walk.

        ``for_action``: a cache hit must also still be under *root*, so an
        action never fires on a control that left the window.
        """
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
        try:
            node = self._locate_fast(root, element)
        except (AmbiguousElementError, ElementNotFoundError):
            raise
        except Exception:
            node = None  # FindAll unavailable or failed: walk instead
        if node is None:
            node = self._locate_walk(root, element)
        self._cache_node(node, element)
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
        from python_computer_use.providers.base import AmbiguousElementError

        uia = self._get_uia()
        root, cached = _cached_root(uia, root)
        pre = "Cached" if cached else "Current"
        want_role, want_name, want_aid = element.identity
        want_rid = element.runtime_id
        matches: list[Any] = []
        stack: list[tuple[Any, int]] = [(root, 0)]
        visited = 0
        hit_cap = False
        deadline = time.monotonic() + _LOCATE_TIMEOUT_S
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
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise AmbiguousElementError(
                f"{len(matches)}+ live elements match {element.role}/{element.name!r} "
                f"(aid={element.automation_id!r}) and none carries the original "
                f"RuntimeId; refusing to guess which one was meant"
            )
        if hit_cap:
            # The walk stopped at the element/depth cap before exhausting the
            # tree, so "not found" is not proven — say so, because the
            # element may exist beyond the cap.
            raise SearchCapError(
                f"Element {element.role}/{element.name!r} not found within the "
                f"search cap ({_LOCATE_MAX_ELEMENTS} nodes / {_LOCATE_TIMEOUT_S:.0f}s); "
                "it may exist deeper in the tree"
            )
        raise ElementNotFoundError(f"Element {element.role}/{element.name!r} no longer in tree")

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
            try:
                getattr(pattern, method)()
            except Exception as exc:
                raise OutcomeUnknownError(
                    f"{method} on {element.role}/{element.name!r} raised "
                    f"{type(exc).__name__}: {exc}; it may have taken effect"
                ) from exc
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
        pat.QueryInterface(uia.mod.IUIAutomationTogglePattern).Toggle()

    def select(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_SELECTION_ITEM, "SelectionItemPattern")
        pat.QueryInterface(uia.mod.IUIAutomationSelectionItemPattern).Select()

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
        pat.QueryInterface(uia.mod.IUIAutomationExpandCollapsePattern).Expand()

    def collapse(self, element: Element) -> None:
        uia, pat = self._pattern_node(element, UIA_EXPAND_COLLAPSE, "ExpandCollapsePattern")
        pat.QueryInterface(uia.mod.IUIAutomationExpandCollapsePattern).Collapse()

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

        # mss.mss() is deprecated as of 10.2.0 in favour of the mss.MSS class;
        # the factory shim is slated for removal, so use the class directly.
        # pyproject pins mss>=10.2 for exactly this reason.
        with mss.MSS() as sct:
            if region is None:
                mon = sct.monitors[0]
                shot = sct.grab(mon)
                rect = Rect(mon["left"], mon["top"], mon["width"], mon["height"])
            else:
                shot = sct.grab(region.__dict__)
                rect = region
            # BGRA -> RGB inside Pillow: mss's .rgb converts in Python (~6x slower).
            img = Image.frombuffer("RGB", shot.size, shot.bgra, "raw", "BGRX", 0, 1)
        src_width = img.width
        scale = 1.0
        if max_width and img.width > max_width:
            height = max(1, round(img.height * max_width / img.width))
            img = img.resize((max_width, height), Image.Resampling.LANCZOS)
            scale = max_width / src_width
        buf = io.BytesIO()
        if fmt == "png":
            # Level 1: ~4x faster than the default 6; UI captures barely grow.
            img.save(buf, "PNG", compress_level=1)
            mime = "image/png"
        else:
            img.save(buf, "JPEG", quality=quality)
            mime = "image/jpeg"
        return Screenshot(png_bytes=buf.getvalue(), rect=rect, mime_type=mime, scale=scale)

    # --- Input -------------------------------------------------------------

    def click(self, x: int, y: int, *, button: str = "left", method: str = "input") -> None:
        if _use_messages(method):
            _post_click(_hwnd_or_raise(x, y), x, y, button)
            return
        _input_click(Point(x, y), button, count=1)

    def double_click(self, x: int, y: int, *, method: str = "input") -> None:
        if _use_messages(method):
            hwnd = _hwnd_or_raise(x, y)
            ox, oy = _client_origin(hwnd)
            lparam = pack_point(x - ox, y - oy)
            _post(hwnd, WM_MOUSEMOVE, 0, lparam)
            _post(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
            _post(hwnd, WM_LBUTTONUP, 0, lparam)
            _post(hwnd, WM_LBUTTONDBLCLK, MK_LBUTTON, lparam)
            _post(hwnd, WM_LBUTTONUP, 0, lparam)
            return
        _input_click(Point(x, y), "left", count=2)

    def right_click(self, x: int, y: int, *, method: str = "input") -> None:
        self.click(x, y, button="right", method=method)

    def hotkey(self, *keys: str) -> None:
        # press_key already parses "ctrl+s"; joining keeps one code path for
        # modifier ordering and release order.
        if not keys:
            raise ProviderError("hotkey() requires at least one key")
        self.press_key("+".join(keys))

    def drag(
        self, start: Point, end: Point, *, button: str = "left", method: str = "input"
    ) -> None:
        if _use_messages(method):
            self._post_drag(_hwnd_or_raise(start.x, start.y), start, end, button)
            return
        down, up = MOUSE_BUTTONS[button]
        _send([_mouse_input(MOUSEEVENTF_ABSMOVE, *_to_absolute(start)), _mouse_input(down)])
        try:
            time.sleep(0.05)
            # Intermediate moves: apps only start a drag after the cursor moves.
            steps = min(max(abs(end.x - start.x), abs(end.y - start.y)), _DRAG_MAX_STEPS)
            for i in range(1, steps):
                p = Point(
                    start.x + (end.x - start.x) * i // steps,
                    start.y + (end.y - start.y) * i // steps,
                )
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
            time.sleep(0.05)
            # Capped: one move per pixel made long drags take seconds.
            steps = min(max(abs(ex - sx), abs(ey - sy)), _DRAG_MAX_STEPS)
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
        # Newlines cannot travel as KEYEVENTF_UNICODE: a U+000A/U+000D scan
        # code is ignored by most controls, so a multi-line string used to
        # collapse into one line.  Map them to real Enter/Tab keystrokes and
        # pace the lines so autocomplete popups (mention lists, markdown
        # list continuation) settle between them.
        from python_computer_use.core.desktop import settled_last_line, strip_auto_list_marker

        lines = _normalize_newlines(text).split("\n")
        typed: list[str] = []
        lagging = False  # the value never caught up once: stop waiting for it
        for index, line in enumerate(lines):
            if index:
                _send([_key_input(VK["enter"]), _key_input(VK["enter"], up=True)])
                time.sleep(_TYPE_LINE_DELAY_S)
                # Markdown editors auto-continue lists: Enter on a "- item"
                # line inserts a fresh "- " before the cursor. Detect it via
                # the focused control's value and drop the typed line's own
                # marker, or the result is "- - item".
                if line.lstrip().startswith(("-", "*", "+")) or re.match(
                    r"\d{1,3}[.)]\s", line.lstrip()
                ):
                    current_line = settled_last_line(
                        self.focused_control, typed[-1], retries=0 if lagging else 4
                    )
                    lagging = lagging or (current_line or "").rstrip() == typed[-1].rstrip()
                    if current_line is not None:
                        line = strip_auto_list_marker(line, current_line)
            typed.append(line)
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
            for i in range(0, len(inputs), 50):
                _send(inputs[i : i + 50])
        return "\n".join(typed)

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
        if _use_messages(method):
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
