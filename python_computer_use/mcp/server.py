from __future__ import annotations

import base64
import json
import sys
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ImageContent, TextContent, ToolAnnotations

from python_computer_use.core.desktop import Desktop
from python_computer_use.core.types import Point, Rect

# Annotation groups: raw input can hit any focused app, so state-changing
# tools are marked destructive.
_RO = ToolAnnotations(read_only_hint=True, destructive_hint=False)
_WR = ToolAnnotations(read_only_hint=False, destructive_hint=True)
_FOCUS = ToolAnnotations(read_only_hint=False, destructive_hint=False)

INSTRUCTIONS = """\
python-computer-use exposes control of the local Windows desktop to the \
MCP client: it can list and focus windows, read UI accessibility trees, \
and click, type, or act in any application, including apps containing \
sensitive or personal data, and including destructive actions (deleting \
files, sending messages, closing windows).

Avoid connecting this server to clients you do not trust, and review \
each tool call before allowing it: `keypress`/`type_text` can reach \
whatever window currently has focus."""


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
    from python_computer_use import __version__

    server = MCPServer(
        name="python-computer-use",
        version=__version__,
        description="Desktop automation: windows, accessibility, vision, input.",
        instructions=INSTRUCTIONS,
    )

    @server.tool(
        description="List visible top-level windows.",
        annotations=_RO,
    )
    def list_windows() -> list[TextContent]:
        return _text([_win_dict(w) for w in _d().list_windows()])

    @server.tool(
        description="Get the currently active (foreground) window.",
        annotations=_RO,
    )
    def get_active_window() -> list[TextContent]:
        w = _d().get_active_window()
        return _text(_win_dict(w) if w else None)

    @server.tool(
        description="Activate (focus) a window by window_id.",
        annotations=_FOCUS,
    )
    def activate_window(window_id: str) -> list[TextContent]:
        _window(window_id).activate()
        return _text({"ok": True, "window_id": window_id})

    @server.tool(
        description="Get info for one window.",
        annotations=_RO,
    )
    def get_window_info(window_id: str) -> list[TextContent]:
        return _text(_win_dict(_window(window_id)))

    @server.tool(
        description=(
            "Capture a pruned accessibility tree of a window. Returns a "
            "snapshot_id and elements with refs. Refs are only valid for "
            "actions taken shortly after; the engine re-validates them."
        ),
        annotations=_RO,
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
        ),
        annotations=_RO,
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

    @server.tool(
        description="Click a previously located element by ref.",
        annotations=_WR,
    )
    def click_element(window_id: str, ref: str) -> list[TextContent]:
        _window(window_id).click_ref(ref)
        return _text({"ok": True, "ref": ref})

    @server.tool(
        description="Set the value of an editable element by ref.",
        annotations=_WR,
    )
    def set_value(window_id: str, ref: str, value: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ElementHandle(_window(window_id), el).set_value(value)
        return _text({"ok": True, "ref": ref})

    @server.tool(
        description="Get details for an element by ref.",
        annotations=_RO,
    )
    def get_element_info(ref: str) -> list[TextContent]:
        return _text(_d().state.get_element(ref).to_dict())

    @server.tool(
        description="Read the current value of an editable element by ref.",
        annotations=_RO,
    )
    def get_value(window_id: str, ref: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        return _text({"ref": ref, "value": ElementHandle(_window(window_id), el).get_value()})

    @server.tool(
        description="Toggle a checkbox/radio element by ref.",
        annotations=_WR,
    )
    def toggle_element(window_id: str, ref: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ElementHandle(_window(window_id), el).toggle()
        return _text({"ok": True, "ref": ref})

    @server.tool(
        description="Select a list/tree item element by ref.",
        annotations=_WR,
    )
    def select_element(window_id: str, ref: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ElementHandle(_window(window_id), el).select()
        return _text({"ok": True, "ref": ref})

    @server.tool(
        description="Expand a collapsible element (menu, tree node) by ref.",
        annotations=_WR,
    )
    def expand_element(window_id: str, ref: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ElementHandle(_window(window_id), el).expand()
        return _text({"ok": True, "ref": ref})

    @server.tool(
        description="Collapse an expanded element by ref.",
        annotations=_WR,
    )
    def collapse_element(window_id: str, ref: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ElementHandle(_window(window_id), el).collapse()
        return _text({"ok": True, "ref": ref})

    @server.tool(
        description=(
            "List the direct children of an element by ref. Cheaper than a full "
            "observe() when you only need one level (menus, list views)."
        ),
        annotations=_RO,
    )
    def get_children(window_id: str, ref: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        kids = ElementHandle(_window(window_id), el).children()
        return _text([k.element.to_dict() for k in kids])

    @server.tool(
        description=(
            "Wait until an element matching the locator appears in the window. "
            "Returns the element, or raises if not found within timeout."
        ),
        annotations=_RO,
    )
    def wait_for_element(
        window_id: str,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        timeout: float = 10.0,
    ) -> list[TextContent]:
        handle = _window(window_id).wait_for_element(
            role=role, name=name, automation_id=automation_id, timeout=timeout
        )
        return _text(handle.element.to_dict())

    @server.tool(
        description=(
            "Wait until an element disappears from the window (or goes "
            "offscreen). Returns true when hidden, false on timeout."
        ),
        annotations=_RO,
    )
    def wait_for_hidden(window_id: str, ref: str, timeout: float = 10.0) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ok = _window(window_id).wait_for_hidden(
            ElementHandle(_window(window_id), el), timeout=timeout
        )
        return _text({"ref": ref, "hidden": ok})

    @server.tool(
        description=(
            "Wait until an element becomes enabled. Returns true when enabled, false on timeout."
        ),
        annotations=_RO,
    )
    def wait_for_enabled(window_id: str, ref: str, timeout: float = 10.0) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ok = _window(window_id).wait_for_enabled(
            ElementHandle(_window(window_id), el), timeout=timeout
        )
        return _text({"ref": ref, "enabled": ok})

    @server.tool(
        description=(
            "Wait until an element transitions from one state to another "
            "(e.g. 'unchecked' -> 'checked'). Unlike wait_for_state it "
            "requires seeing the from-state first. Returns true on "
            "transition, false on timeout."
        ),
        annotations=_RO,
    )
    def wait_for_state_change(
        window_id: str, ref: str, from_state: str, to_state: str, timeout: float = 10.0
    ) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ok = _window(window_id).wait_for_state_change(
            ElementHandle(_window(window_id), el), from_state, to_state, timeout=timeout
        )
        return _text({"ref": ref, "transitioned": ok})

    @server.tool(
        description=(
            "Wait until the window's UI stops changing for `settle` seconds "
            "(two captures `settle` apart agree). Returns true when stable, "
            "false on timeout."
        ),
        annotations=_RO,
    )
    def wait_for_stable(
        window_id: str, timeout: float = 10.0, settle: float = 0.5
    ) -> list[TextContent]:
        ok = _window(window_id).wait_for_stable(timeout=timeout, settle=settle)
        return _text({"window_id": window_id, "stable": ok})

    @server.tool(
        description=(
            "Wait until the window becomes the foreground (active) window. "
            "Returns true when active, false on timeout."
        ),
        annotations=_RO,
    )
    def wait_for_active(window_id: str, timeout: float = 10.0) -> list[TextContent]:
        ok = _window(window_id).wait_for_active(timeout=timeout)
        return _text({"window_id": window_id, "active": ok})

    @server.tool(
        description=(
            "Wait until a window whose title contains the given substring "
            "appears. Returns the window info, or raises on timeout."
        ),
        annotations=_RO,
    )
    def wait_for_window(title: str, timeout: float = 10.0) -> list[TextContent]:
        from python_computer_use.providers.base import WaitTimeout

        try:
            w = _d().wait_for_window(title, timeout=timeout)
        except WaitTimeout as exc:
            return _text({"error": str(exc)})
        return _text(_win_dict(w))

    @server.tool(
        description=(
            "Wait until a window is closed (gone or hidden). Returns true "
            "when closed, false on timeout."
        ),
        annotations=_RO,
    )
    def wait_for_window_closed(window_id: str, timeout: float = 10.0) -> list[TextContent]:
        ok = _d().wait_for_window_closed(window_id, timeout=timeout)
        return _text({"window_id": window_id, "closed": ok})

    @server.tool(
        description="Verify that an element's value equals the expected string.",
        annotations=_RO,
    )
    def verify_value(window_id: str, ref: str, expected: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ok = _window(window_id).verify_value(ElementHandle(_window(window_id), el), expected)
        return _text({"ref": ref, "verified": ok})

    @server.tool(
        description="Verify that an element's states contain the given state.",
        annotations=_RO,
    )
    def verify_state(window_id: str, ref: str, state: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ok = _window(window_id).verify_state(ElementHandle(_window(window_id), el), state)
        return _text({"ref": ref, "verified": ok})

    @server.tool(
        description="Verify that an element is visible (not offscreen).",
        annotations=_RO,
    )
    def verify_visible(window_id: str, ref: str) -> list[TextContent]:
        el = _d().state.get_element(ref)
        from python_computer_use.core.desktop import ElementHandle

        ok = _window(window_id).verify_visible(ElementHandle(_window(window_id), el))
        return _text({"ref": ref, "verified": ok})

    @server.tool(
        description=(
            "Execute multiple element actions in one call. Each step is a dict "
            "with 'action' (click/set_value/toggle/select/expand/collapse/get_value), "
            "'ref', optional 'value', and optional 'verify' (value/state/visible) "
            "with 'expected'. Returns per-step results. Step failures don't abort."
        ),
        annotations=_WR,
    )
    def batch(window_id: str, steps: str) -> list[TextContent]:
        import json as _json

        parsed = _json.loads(steps)
        return _text(_window(window_id).batch(parsed))

    @server.tool(
        description=(
            "Screenshot of the ENTIRE virtual desktop (all monitors). "
            "Coordinates in the returned rect use the virtual-desktop space: "
            "(0,0) is the top-left of the primary monitor, monitors to the "
            "left have negative coordinates. Pixels are physical (DPI-aware)."
        ),
        annotations=_RO,
    )
    def screenshot() -> list[ImageContent]:
        return _image(_d().screenshot())

    @server.tool(
        description=(
            "Screenshot of a specific window (its current on-screen rect, "
            "read live so moved/resized windows are captured correctly)."
        ),
        annotations=_RO,
    )
    def screenshot_window(window_id: str) -> list[ImageContent]:
        return _image(_window(window_id).screenshot())

    @server.tool(
        description=(
            "Screenshot of an arbitrary screen region in virtual-desktop "
            "coordinates (may span monitors; left/top may be negative)."
        ),
        annotations=_RO,
    )
    def screenshot_region(left: int, top: int, width: int, height: int) -> list[ImageContent]:
        return _image(_d().screenshot(Rect(left, top, width, height)))

    @server.tool(
        description="Click at absolute screen coordinates.",
        annotations=_WR,
    )
    def click(x: int, y: int, button: str = "left") -> list[TextContent]:
        _d().click(x, y, button=button)
        return _text({"ok": True})

    @server.tool(
        description="Right-click at absolute screen coordinates (context menu).",
        annotations=_WR,
    )
    def right_click(x: int, y: int) -> list[TextContent]:
        _d().right_click(x, y)
        return _text({"ok": True})

    @server.tool(
        description="Double-click at absolute screen coordinates.",
        annotations=_WR,
    )
    def double_click(x: int, y: int) -> list[TextContent]:
        _d().double_click(x, y)
        return _text({"ok": True})

    @server.tool(
        description=(
            'Press several keys together, e.g. keys=["ctrl", "shift", "s"]. '
            'Equivalent to keypress("ctrl+shift+s") but takes a list.'
        ),
        annotations=_WR,
    )
    def hotkey(keys: list[str]) -> list[TextContent]:
        _d().hotkey(*keys)
        return _text({"ok": True})

    @server.tool(
        description="Type text into the focused control.",
        annotations=_WR,
    )
    def type_text(text: str) -> list[TextContent]:
        _d().type_text(text)
        return _text({"ok": True})

    @server.tool(
        description='Press a key or chord, e.g. "enter", "ctrl+s", "alt+f4".',
        annotations=_WR,
    )
    def keypress(key: str) -> list[TextContent]:
        _d().press_key(key)
        return _text({"ok": True})

    @server.tool(
        description="Scroll at a position. dy>0 scrolls up, dx>0 right.",
        annotations=_WR,
    )
    def scroll(x: int, y: int, dx: int = 0, dy: int = 0) -> list[TextContent]:
        _d().scroll(x, y, dx=dx, dy=dy)
        return _text({"ok": True})

    @server.tool(
        description="Drag from one point to another.",
        annotations=_WR,
    )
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

    print(
        "\n"
        "[python-computer-use] This server exposes control of the local Windows "
        "desktop (window focus, UI-tree reads, click/type) to the MCP client. "
        "Avoid sharing sensitive or personal information you do not want the "
        "client to see or act on."
        "\n",
        file=sys.stderr,
    )
    asyncio.run(build_server().run_stdio_async())


if __name__ == "__main__":
    main()
