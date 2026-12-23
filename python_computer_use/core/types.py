from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

# "input" = real mouse (moves the cursor); "message" = posted (many apps ignore it).
MOUSE_METHODS = ("input", "message")


@dataclass(frozen=True)
class Point:
    x: int
    y: int


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    width: int
    height: int

    @property
    def center(self) -> Point:
        return Point(self.left + self.width // 2, self.top + self.height // 2)


@dataclass(frozen=True)
class Monitor:
    """One physical monitor, in virtual-desktop (physical pixel) coordinates.

    ``rect`` follows the same convention as every other screen rect in the
    engine: (0, 0) is the PRIMARY monitor's top-left, so monitors left of or
    above it have negative left/top and the union of all monitors is the
    virtual desktop.
    """

    rect: Rect
    is_primary: bool = False
    name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "left": self.rect.left,
            "top": self.rect.top,
            "width": self.rect.width,
            "height": self.rect.height,
            "is_primary": self.is_primary,
            "name": self.name,
        }


@dataclass(frozen=True)
class WindowInfo:
    window_id: str
    title: str
    process_name: str
    rect: Rect
    is_active: bool
    is_visible: bool


@dataclass
class Element:
    ref: str
    role: str
    name: str
    automation_id: str
    enabled: bool
    rect: Rect
    parent_ref: str | None
    window_id: str = ""
    # Stable identity used to re-locate the element after UI changes.
    identity: tuple[str, str, str] = field(compare=False, default=("", "", ""))
    # UIA RuntimeId: unique within the provider's process lifetime, but NOT
    # stable across app restarts or UI reconstruction. Used as a fast
    # re-locate hint; identity remains the fallback when it no longer matches.
    runtime_id: tuple[int, ...] = field(compare=False, default=())
    # Phase 2: supported UIA pattern names (e.g. "invoke", "value", "toggle").
    patterns: tuple[str, ...] = field(compare=False, default=())
    # Phase 2: current ValuePattern text, when the element supports it.
    value: str | None = field(compare=False, default=None)
    # Phase 2: state flags (e.g. "checked", "expanded", "selected", "offscreen").
    states: tuple[str, ...] = field(compare=False, default=())
    help_text: str = field(compare=False, default="")
    offscreen: bool = field(compare=False, default=False)
    # Transient parent link set by the provider before refs exist.
    # StateManager.new_snapshot resolves it into parent_ref, then clears it.
    _parent: Element | None = field(compare=False, default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "role": self.role,
            "name": self.name,
            "automation_id": self.automation_id,
            "enabled": self.enabled,
            "rect": {
                "left": self.rect.left,
                "top": self.rect.top,
                "width": self.rect.width,
                "height": self.rect.height,
            },
            "parent_ref": self.parent_ref,
            "patterns": list(self.patterns),
            "value": self.value,
            "states": list(self.states),
            "help_text": self.help_text,
            "offscreen": self.offscreen,
        }


@dataclass
class TreeCapture:
    """Result of a provider tree capture.

    ``truncated`` is True when the walk stopped at ``max_elements``/
    ``max_depth`` before the tree was exhausted. Callers must surface this
    instead of silently presenting a partial tree as complete — an agent
    that believes it saw the whole UI will miss controls that exist beyond
    the cap.
    """

    elements: list[Element]
    truncated: bool = False


@dataclass
class Snapshot:
    snapshot_id: str
    window_id: str
    elements: list[Element]
    created_at: float = field(default_factory=time.time)

    def get(self, ref: str) -> Element | None:
        for e in self.elements:
            if e.ref == ref:
                return e
        return None


@dataclass
class Screenshot:
    """A captured image plus the screen rect it covers.

    ``rect`` is always in virtual-desktop coordinates (the space click
    coordinates live in). When the image was downscaled to respect a
    ``max_width`` cap, ``scale`` = image width / rect width and the encoded
    image is smaller than ``rect`` — coordinates still map to ``rect``.
    """

    png_bytes: bytes
    rect: Rect
    mime_type: str = "image/png"
    scale: float = 1.0

    @property
    def width(self) -> int:
        return self.rect.width

    @property
    def height(self) -> int:
        return self.rect.height

    @property
    def image_width(self) -> int:
        return max(1, round(self.rect.width * self.scale))

    @property
    def image_height(self) -> int:
        return max(1, round(self.rect.height * self.scale))

    def to_desktop(self, x: int, y: int) -> Point:
        """Map a pixel of the (possibly downscaled) image to desktop coordinates."""
        if not (0 <= x < self.image_width and 0 <= y < self.image_height):
            raise ValueError(
                f"({x}, {y}) is outside the {self.image_width}x{self.image_height} image"
            )
        dx = min(self.rect.width - 1, int((x + 0.5) / self.scale))
        dy = min(self.rect.height - 1, int((y + 0.5) / self.scale))
        return Point(self.rect.left + dx, self.rect.top + dy)
