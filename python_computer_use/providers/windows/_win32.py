"""Win32 through ctypes: DPI awareness, SendInput, windows, monitors, posted messages.

Importing this module makes the process Per-Monitor-V2 DPI aware, which must
happen before any UIA or GDI call, and fails off Windows (no ``ctypes.WinDLL``).
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wt
import functools
from typing import Any

from python_computer_use.core.keys import EXTENDED_VKS
from python_computer_use.core.monitors import input_axis, pack_point
from python_computer_use.core.types import Monitor, Point, Rect
from python_computer_use.providers._common import send_in_order
from python_computer_use.providers.base import OutcomeUnknownError, ProviderError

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
        msg = f"SendInput sent {sent}/{n} (error {ctypes.get_last_error()})"  # type: ignore[attr-defined]
        # Some events already reached the app (a key or button may be down).
        raise OutcomeUnknownError(msg) if sent else ProviderError(msg)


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
    # Once the button-down is queued, a rejected button-up is a partial click.
    send_in_order(functools.partial(_post, hwnd, m, w, lparam) for m, w in ((pdown, mk), (pup, 0)))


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
