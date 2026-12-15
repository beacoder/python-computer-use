from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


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

    def contains(self, p: Point) -> bool:
        return (
            self.left <= p.x < self.left + self.width and self.top <= p.y < self.top + self.height
        )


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
    # Phase 2: supported UIA pattern names (e.g. "invoke", "value", "toggle").
    patterns: tuple[str, ...] = field(compare=False, default=())
    # Phase 2: current ValuePattern text, when the element supports it.
    value: str | None = field(compare=False, default=None)
    # Phase 2: state flags (e.g. "checked", "expanded", "selected", "offscreen").
    states: tuple[str, ...] = field(compare=False, default=())
    help_text: str = field(compare=False, default="")
    offscreen: bool = field(compare=False, default=False)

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
    png_bytes: bytes
    rect: Rect

    @property
    def width(self) -> int:
        return self.rect.width

    @property
    def height(self) -> int:
        return self.rect.height
