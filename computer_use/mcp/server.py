from __future__ import annotations

import base64
import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ImageContent, TextContent

from computer_use.core.desktop import Desktop
from computer_use.core.types import Point, Rect

_desktop: Desktop | None = None


def _d() -> Desktop:
    global _desktop
    if _desktop is None:
        _desktop = Desktop()
    return _desktop


def _text(payload: Any) -> list[TextContent]:
    if isinstance(payload, str):
        return [TextContent(type="text", text=payload)]
    return [TextContent(type="text", text=json.dumps(payload, indent=2, default=str))]


def _image(shot) -> list[ImageContent]:
    return [
        ImageContent(
            type="image",
            data=base64.b64encode(shot.png_bytes).decode("ascii"),
            mime_type="image/png",
        )
    ]


def _window(window_id: str):
    for w in _d().list_windows():
        if w.window_id == window_id:
            return w
    raise LookupError(f"Unknown window_id: {window_id}")


def build_server() -> MCPServer:
    server = MCPServer(
        name="python-computer-use",
        version="0.1.0",
        description="Desktop automation: windows, accessibility, vision, input.",
    )

    @server.tool(description="List visible top-level windows.")
    def list_windows() -> list[TextContent]:
        return _text([_win_dict(w) for w in _d().list_windows()])

    @server.tool(description="Get the currently active (foreground) window.")
    def get_active_window() -> list[TextContent]:
        w = _d().get_active_window()
        return _text(_win_dict(w) if w else None)

    @server.tool(description="Activate (focus) a window by window_id.")
    def activate_window(window_id: str) -> list[TextContent]:
        _window(window_id).activate()
        return _text({"ok": True, "window_id": window_id})

    @server.tool(description="Get info for one window.")
    def get_window_info(window_id: str) -> list[TextContent]:
        return _text(_win_dict(_window(window_id)))

    @server.tool(
        description=(
            "Capture a pruned accessibility tree of a window. Returns a "
            "snapshot_id and elements with refs. Refs are only valid for "
            "actions taken shortly after; the engine re-validates them."
        )
    )
    def observe(
        window_id: str,
        max_depth: int = 8,
        max_elements: int = 500,
        include_offscreen: bool = False,
    ) -> list[TextContent]:
        return _text(
            _window(window_id).observe(
                max_depth=max_depth,
                max_elements=max_elements,
                include_offscreen=include_offscreen,
            )
        )

    @server.tool(
        description=(
            "Find an element in a window by role/name/automation_id. "
            "Returns the element with a ref usable by click_element/set_value."
        )
    )
    def find_elements(
        window_id: str,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        limit: int = 20,
    ) -> list[TextContent]:
        w = _window(window_id)
        els = w.find_all(role=role, name=name, automation_id=automation_id)
        return _text([e.element.to_dict() for e in els[:limit]])

    @server.tool(description="Click a previously located element by ref.")
    def click_element(window_id: str, ref: str) -> list[TextContent]:
        _window(window_id).click_ref(ref)
        return _text({"ok": True, "ref": ref})

    @server.tool(description="Set the value of an editable element by ref.")
    def set_value(window_id: str, ref: str, value: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from computer_use.core.desktop import ElementHandle

        ElementHandle(_window(window_id), el).set_value(value)
        return _text({"ok": True, "ref": ref})

    @server.tool(description="Get details for an element by ref.")
    def get_element_info(ref: str) -> list[TextContent]:
        return _text(_d().state.get_element(ref).to_dict())

    @server.tool(
        description=(
            "Take a screenshot (full virtual screen or a region) and return it as an image."
        )
    )
    def screenshot(
        left: int | None = None,
        top: int | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> list[ImageContent]:
        region = None
        if left is not None and top is not None and width and height:
            region = Rect(left, top, width, height)
        return _image(_d().screenshot(region))

    @server.tool(description="Click at absolute screen coordinates.")
    def click(x: int, y: int, button: str = "left") -> list[TextContent]:
        _d().click(x, y, button=button)
        return _text({"ok": True})

    @server.tool(description="Type text into the focused control.")
    def type_text(text: str) -> list[TextContent]:
        _d().type_text(text)
        return _text({"ok": True})

    @server.tool(description='Press a key or chord, e.g. "enter", "ctrl+s", "alt+f4".')
    def keypress(key: str) -> list[TextContent]:
        _d().press_key(key)
        return _text({"ok": True})

    @server.tool(description="Scroll at a position. dy>0 scrolls up, dx>0 right.")
    def scroll(x: int, y: int, dx: int = 0, dy: int = 0) -> list[TextContent]:
        _d().scroll(x, y, dx=dx, dy=dy)
        return _text({"ok": True})

    @server.tool(description="Drag from one point to another.")
    def drag(
        start_x: int, start_y: int, end_x: int, end_y: int, button: str = "left"
    ) -> list[TextContent]:
        _d().drag(Point(start_x, start_y), Point(end_x, end_y), button=button)
        return _text({"ok": True})

    return server


def _win_dict(w) -> dict:
    i = w.info()
    return {
        "window_id": i.window_id,
        "title": i.title,
        "process_name": i.process_name,
        "rect": {
            "left": i.rect.left,
            "top": i.rect.top,
            "width": i.rect.width,
            "height": i.rect.height,
        },
        "is_active": i.is_active,
    }


def main() -> None:
    import asyncio

    asyncio.run(build_server().run_stdio_async())


if __name__ == "__main__":
    main()
