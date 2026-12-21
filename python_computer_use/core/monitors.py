"""Multi-monitor placement: which screen a window should live on.

Pure geometry — no OS calls. The provider supplies the physical monitors and
the terminal's rect; the rules here decide whether a window has to be moved so
the person watching can still see the terminal that drives the automation.
"""

from __future__ import annotations

from python_computer_use.core.types import Monitor, Rect


def overlap_area(a: Rect, b: Rect) -> int:
    """Area of the intersection of two rects (0 when they do not touch)."""
    width = min(a.left + a.width, b.left + b.width) - max(a.left, b.left)
    height = min(a.top + a.height, b.top + b.height) - max(a.top, b.top)
    return width * height if width > 0 and height > 0 else 0


def monitor_for(rect: Rect, monitors: list[Monitor]) -> Monitor | None:
    """The monitor *rect* is on (largest overlap), or None when off-screen.

    A maximized window reports the monitor's own rect, and a window dragged
    across a boundary belongs to whichever monitor it covers most.
    """
    best: Monitor | None = None
    best_area = 0
    for monitor in monitors:
        area = overlap_area(rect, monitor.rect)
        if area > best_area:
            best, best_area = monitor, area
    if best is not None:
        return best
    center = rect.center
    for monitor in monitors:
        m = monitor.rect
        if m.left <= center.x < m.left + m.width and m.top <= center.y < m.top + m.height:
            return monitor
    return None


def placement(rect: Rect, monitor: Monitor) -> Rect:
    """*rect* re-homed onto *monitor*: same size (clamped), centred."""
    width = min(rect.width, monitor.rect.width)
    height = min(rect.height, monitor.rect.height)
    left = monitor.rect.left + max(0, (monitor.rect.width - width) // 2)
    top = monitor.rect.top + max(0, (monitor.rect.height - height) // 2)
    return Rect(left, top, width, height)


def monitor_away_from(
    monitors: list[Monitor],
    *,
    avoid: Rect | None,
    current: Rect,
) -> Monitor | None:
    """The monitor to move a window on *current* to so *avoid* is not visible.

    ``avoid`` is the terminal's rect: the window is moved only when it shares
    the terminal's monitor, so a window the user already placed elsewhere is
    left alone. Returns None when no move is needed (or possible): fewer than
    two monitors, no terminal rect, the terminal is not on any monitor, or the
    window already sits on a monitor the terminal is not on. Candidates that
    do not overlap the terminal at all win, then the roomiest monitor (a bigger
    screen is easier to watch), then left/top so the choice is deterministic.
    """
    if len(monitors) < 2 or avoid is None:
        return None
    blocked = monitor_for(avoid, monitors)
    if blocked is None:
        return None
    current_monitor = monitor_for(current, monitors)
    if current_monitor is not None and current_monitor is not blocked:
        return None
    candidates = [m for m in monitors if m is not blocked]
    return min(
        candidates,
        default=None,
        key=lambda m: (
            overlap_area(avoid, m.rect) > 0,
            -m.rect.width * m.rect.height,
            m.rect.left,
            m.rect.top,
        ),
    )


def input_axis(value: int, origin: int, size: int) -> int:
    """Map a virtual-desktop pixel to absolute mouse input (0..65535), clamped.

    0 is the first pixel and 65535 the last, hence the division by size - 1.
    """
    if size <= 1:
        return 0
    return max(0, min(65535, round((value - origin) * 65535 / (size - 1))))


def pack_point(x: int, y: int) -> int:
    """Pack a point into a Win32 LPARAM: two 16-bit words, negative values kept."""
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)
