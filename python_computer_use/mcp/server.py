from __future__ import annotations

import base64
import functools
import json
import sys
import time
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ImageContent, TextContent, ToolAnnotations

from python_computer_use.core.desktop import (
    DEEP_MAX_DEPTH,
    DEEP_MAX_ELEMENTS,
    Desktop,
    ElementHandle,
    Window,
)
from python_computer_use.core.types import Point, Rect
from python_computer_use.providers.base import ElementNotFoundError

_RO = ToolAnnotations(read_only_hint=True, destructive_hint=False)
_WR = ToolAnnotations(read_only_hint=False, destructive_hint=True)
_FOCUS = ToolAnnotations(read_only_hint=False, destructive_hint=False)

# Literal types put the allowed values into the JSON schema as an enum.
ObserveMode = Literal[
    "tree", "find", "children", "info", "screenshot", "screenshot_window", "screenshot_region"
]
ActAction = Literal[
    "click_element",
    "set_value",
    "get_value",
    "toggle",
    "select",
    "expand",
    "collapse",
    "type_text",
    "keypress",
    "hotkey",
    "click",
    "double_click",
    "right_click",
    "scroll",
    "drag",
]
WaitCondition = Literal[
    "element",
    "hidden",
    "enabled",
    "state",
    "state_change",
    "value",
    "stable",
    "active",
    "window",
    "window_closed",
]
VerifyCheck = Literal["value", "state", "visible", "focus"]
ImageFormat = Literal["png", "jpeg"]
MouseButton = Literal["left", "right", "middle"]
OnError = Literal["stop", "continue", "abort"]


# Required parameters per mode/action, checked at the top of each tool.
# The asserts left in the branches only narrow types for pyright.
_EL = ("window_id", "ref")
_XY = ("x", "y")
_OBSERVE_REQUIRES: dict[str, tuple[str, ...]] = {
    "tree": ("window_id",),
    "find": ("window_id",),
    "children": _EL,
    "info": ("ref",),
    "screenshot": (),
    "screenshot_window": ("window_id",),
    "screenshot_region": ("left", "top", "width", "height"),
}
_ACT_REQUIRES: dict[str, tuple[str, ...]] = {
    "click_element": _EL,
    "set_value": (*_EL, "value"),
    "get_value": _EL,
    "toggle": _EL,
    "select": _EL,
    "expand": _EL,
    "collapse": _EL,
    "type_text": ("text",),
    "keypress": ("key",),
    "hotkey": ("keys",),
    "click": _XY,
    "double_click": _XY,
    "right_click": _XY,
    "scroll": _XY,
    "drag": ("start_x", "start_y", "end_x", "end_y"),
}
_WAIT_REQUIRES: dict[str, tuple[str, ...]] = {
    "element": ("window_id",),
    "hidden": _EL,
    "enabled": _EL,
    "state": (*_EL, "state"),
    "state_change": (*_EL, "from_state", "to_state"),
    "value": (*_EL, "expected"),
    "stable": ("window_id",),
    "active": ("window_id",),
    "window": ("title",),
    "window_closed": ("window_id",),
}
_VERIFY_REQUIRES: dict[str, tuple[str, ...]] = {
    "value": ("expected",),
    "state": ("state",),
    "visible": (),
    "focus": (),
}


def _require(context: str, names: tuple[str, ...], args: dict[str, Any]) -> None:
    """Raise a ValueError naming every missing parameter, so the model can fix the call."""
    missing = [n for n in names if args.get(n) is None]
    if missing:
        raise ValueError(f"{context} requires {', '.join(missing)}")


def _parse_steps(steps: list[dict[str, Any]] | str) -> list[dict[str, Any]]:
    """Accept batch steps as a JSON array or a JSON-encoded string of one."""
    parsed = json.loads(steps) if isinstance(steps, str) else steps
    if not isinstance(parsed, list) or not all(isinstance(s, dict) for s in parsed):
        raise ValueError("steps must be a JSON array of step objects")
    return parsed


def _keep_error_text(fn):
    """Re-raise tool exceptions as ToolError so the cause reaches the client.

    mcp 2.x hides the text of any exception that is not a ToolError: the
    client only sees the opaque "Error executing tool <name>" while the real
    cause (a COMError from a dead window, an unknown window_id, ...) stays in
    the server log.  Wrapping the cause text into a deliberate ToolError
    keeps the same is_error channel but the model can actually read and act
    on what went wrong.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc

    return wrapper


def _timed(fn):
    """Stamp ``elapsed_ms`` onto a tool's dict-shaped JSON payload.

    Wall time per tool call is the only ground truth for tuning: UIA walks,
    screenshots and waits dominate a session, and guessing their cost from
    external timestamps cannot say which call was slow. The outer JSON object
    is the payload for ``act``/``observe``/``wait``/``verify`` (and the meta
    block for screenshots); list-valued responses are left untouched so their
    shape stays stable for callers.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        started = time.perf_counter()
        out = fn(*args, **kwargs)
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        blocks = list(out) if isinstance(out, list) else []
        for i, block in enumerate(blocks):
            if getattr(block, "type", None) != "text":
                continue
            try:
                data = json.loads(block.text)
            except Exception:
                continue
            if isinstance(data, dict):
                data["elapsed_ms"] = elapsed
                blocks[i] = _text(data)[0]
                return blocks
        return out

    return wrapper


# Usage guidance ("when to use / when NOT to use") lives here in the
# server-level instructions rather than in each tool's description, so the
# descriptions stay short contracts and the guidance is always in context.
# Mirrors the per-tool ``instructions`` attribute of python_agent_harness.
_SAFETY_INSTRUCTIONS = """\
python-computer-use exposes control of the local Windows desktop to the \
MCP client: it can list and focus windows, read UI accessibility trees, \
and click, type, or act in any application, including apps containing \
sensitive or personal data, and including destructive actions (deleting \
files, sending messages, closing windows).

Avoid connecting this server to clients you do not trust, and review \
each tool call before allowing it: `act`/`batch` can reach whatever \
window currently has focus."""

_TOOL_INSTRUCTIONS = {
    "list_windows": """\
**When to use `list_windows`:**
- Use this first to find the window_id of the application you want to interact with.
- Discovering which apps are running, or a window's title/process/rect/is_active.
""",
    "get_active_window": """\
**When to use `get_active_window`:**
- To find out which window will receive keyboard input from act/batch.
""",
    "activate_window": """\
**When to use `activate_window`:**
- Before typing or using keyboard shortcuts when the target window is not
  already in the foreground.
- Multi-monitor hosts: it also moves the window off the terminal's monitor
  (prefer_free_monitor, default on) so the user can watch the progress.

**When ok=false:**
- The window did NOT become foreground — do not proceed with keyboard input
  on the assumption that focus landed. Re-activate or investigate.
""",
    "observe": """\
**When to use `observe`:**
- Always observe before acting; observe again when an action fails or the
  UI state is unexpected.
- mode='find': when searching for a specific control.
- mode='children': when you only need one level (menus, list views).
- mode='screenshot': when visual appearance, layout, or spatial
  relationships are needed, or when the accessibility tree
  doesn't expose the required information.
""",
    "act": """\
**When to use `act`:**
- Single actions where you need to verify the result before proceeding.

**When NOT to use `act`:**
- For predictable multi-step sequences → use `batch`.
""",
    "batch": """\
**When to use `batch`:**
- The target elements and action sequence are already understood.
- Batch independent actions whenever possible.

**When NOT to use `batch`:**
- To explore an unfamiliar UI → observe first, then batch only when you
  know the full sequence.
""",
    "wait": """\
**When to use `wait`:**
- After triggering an async operation (e.g. clicking Save), to wait for
  the UI to reflect the change before proceeding.
""",
    "verify": """\
**When to use `verify`:**
- After an action, to check that the operation actually succeeded — don't
  assume success just because the tool returned ok.

**If verification fails:** observe again and revise your plan — don't
blindly repeat the action.
""",
}

INSTRUCTIONS = "\n\n".join([_SAFETY_INSTRUCTIONS, "\n".join(_TOOL_INSTRUCTIONS.values())])

_desktop: Desktop | None = None


def _d() -> Desktop:
    global _desktop
    if _desktop is None:
        _desktop = Desktop()
    return _desktop


# Element fields omitted when empty: on a 500-element tree they are ~40% of
# the payload. ref/role/name/enabled/rect are always present.
_ELEMENT_OPTIONAL = {
    "automation_id": "",
    "parent_ref": None,
    "patterns": [],
    "value": None,
    "states": [],
    "help_text": "",
    "offscreen": False,
}


def _slim(obj: Any) -> Any:
    """Drop empty optional fields from every element dict in *obj*."""
    if isinstance(obj, list):
        return [_slim(v) for v in obj]
    if not isinstance(obj, dict):
        return obj
    is_element = "ref" in obj and "role" in obj and "rect" in obj
    return {
        k: _slim(v)
        for k, v in obj.items()
        if not (is_element and k in _ELEMENT_OPTIONAL and v == _ELEMENT_OPTIONAL[k])
    }


def _text(payload: Any) -> list[TextContent | ImageContent]:
    if isinstance(payload, str):
        return [TextContent(type="text", text=payload)]
    text = json.dumps(_slim(payload), separators=(",", ":"), ensure_ascii=False, default=str)
    return [TextContent(type="text", text=text)]


def _image(shot) -> list[TextContent | ImageContent]:
    """Encode a screenshot as MCP content: the image plus a size/scale note.

    The note tells the model the image may have been downscaled (max_width)
    so it knows to crop a region when small text must be read, and that
    click coordinates still live in the ``source`` (virtual-desktop) space,
    not the image-pixel space.
    """
    meta = {
        "image": {
            "width": shot.image_width,
            "height": shot.image_height,
            "mime_type": shot.mime_type,
            "scale": shot.scale,
            "source": {
                "left": shot.rect.left,
                "top": shot.rect.top,
                "width": shot.rect.width,
                "height": shot.rect.height,
            },
        }
    }
    return [
        ImageContent(
            type="image",
            data=base64.b64encode(shot.png_bytes).decode("ascii"),
            mime_type=shot.mime_type,
        ),
        TextContent(type="text", text=json.dumps(meta)),
    ]


# Default width cap for full-desktop and window captures. 2560px+ screenshots
# are mostly wasted tokens (a 2560x1600 PNG can reach 5 MB on photo-heavy
# pages) while 1600px still keeps ~14px UI text legible.
_DEFAULT_MAX_WIDTH = 1600

_TREE_MAX_DEPTH, _TREE_MAX_ELEMENTS = 8, 500
# mode='find' is a targeted search and never returns the whole walk to the
# model, so it can afford a deeper/wider budget than the tree view: browser
# pages nest their fields far below the window chrome (Chrome's release-notes
# textarea sits ~20 levels down, past the first 500 nodes).
_FIND_MAX_DEPTH, _FIND_MAX_ELEMENTS = DEEP_MAX_DEPTH, DEEP_MAX_ELEMENTS


def _window(window_id: str) -> Window:
    """One window by id: a single provider lookup, not a full window enumeration."""
    try:
        return Window(_d(), _d().provider.get_window_info(window_id))
    except (KeyError, ElementNotFoundError) as exc:
        raise LookupError(f"Unknown window_id: {window_id} ({exc})") from None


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


def _batch_content(result: dict) -> list[TextContent | ImageContent]:
    """Move screenshot steps' base64 out of the JSON into image blocks.

    Each such step keeps ``image_index``: its position among the image blocks.
    """
    images: list[ImageContent] = []
    for step in result.get("results", []):
        data = step.pop("image", None)
        if data is not None:
            step["image_index"] = len(images)
            images.append(ImageContent(type="image", data=data, mime_type=step["mime_type"]))
    return [*_text(result), *images]


def build_server() -> MCPServer:
    from python_computer_use import __version__

    server = MCPServer(
        name="python-computer-use",
        version=__version__,
        description="Desktop automation: windows, accessibility, vision, input.",
        instructions=INSTRUCTIONS,
    )

    # ── Window management (3 tools) ──────────────────────────────────

    @server.tool(
        description=(
            "List all visible top-level windows. Returns window_id, title, "
            "process_name, rect, and is_active for each."
        ),
        annotations=_RO,
    )
    @_keep_error_text
    @_timed
    def list_windows() -> list[TextContent | ImageContent]:
        return _text([_win_dict(w) for w in _d().list_windows()])

    @server.tool(
        description=("Get the currently active (foreground) window."),
        annotations=_RO,
    )
    @_keep_error_text
    @_timed
    def get_active_window() -> list[TextContent | ImageContent]:
        w = _d().get_active_window()
        return _text(_win_dict(w) if w else None)

    @server.tool(
        description=(
            "Activate (focus) a window by window_id.\n\n"
            "SELF-VERIFIED: after the activate call the server polls the "
            "foreground window, because Windows can silently refuse to move "
            "focus (foreground lock, another window stealing it back). "
            "Returns {ok, window_id, active, attempts, foreground}: ok=false "
            "means the window did NOT become foreground within timeout. The "
            "provider escalates (AttachThreadInput / ALT tap / "
            "minimize+restore) and the server retries up to 'attempts' times "
            "and requires the window to stay foreground briefly (focus "
            "stolen right after landing counts as a failure). 'foreground' "
            "names the window that actually has focus, so a thief (snap "
            "assist, launcher, another app) is visible in the result.\n\n"
            "MULTI-MONITOR: with prefer_free_monitor (default true) a window "
            "that sits on the monitor where the terminal runs is moved to "
            "another monitor first (maximize state preserved), so the user "
            "can watch the automation. When a relocation was attempted the "
            "result carries 'monitor': {moved, monitor, detail?}; moved=false "
            "means the window stayed put (move refused or it did not land). "
            "Single-monitor hosts report no 'monitor' key and nothing moves. "
            "Pass prefer_free_monitor=false to leave the window where it is."
        ),
        annotations=_FOCUS,
    )
    @_keep_error_text
    @_timed
    def activate_window(
        window_id: str,
        timeout: float = 1.5,
        attempts: int = 3,
        prefer_free_monitor: bool = True,
    ) -> list[TextContent | ImageContent]:
        res = _window(window_id).activate(
            timeout=timeout,
            attempts=attempts,
            prefer_free_monitor=prefer_free_monitor,
        )
        return _text({"ok": res["active"], **res})

    # ── Agent-facing tools (5 tools) ─────────────────────────────────

    @server.tool(
        description=(
            "Inspect the current UI.\n\n"
            "Modes:\n"
            "- mode='tree' (default): Capture a pruned accessibility tree of "
            "the window. Returns snapshot_id and elements with refs. Refs are "
            "only valid for actions taken shortly after; the engine "
            "re-validates them on every use.\n"
            "- mode='find': Find elements by role/name/automation_id. Returns "
            "matching elements with refs. Searches the whole window inside "
            "the app (UIA FindAll; max_elements caps the results, default "
            "3000), so it is far cheaper than mode='tree'. Roles are UIA "
            "control types: text fields are 'edit', multiline text areas "
            "usually 'edit' or 'document'.\n"
            "- mode='children': List direct children of an element by ref.\n"
            "- mode='info': Get details for a single element by ref.\n"
            "- mode='screenshot': Capture the entire virtual desktop (all "
            "monitors). Returns an image plus a metadata block "
            "{image: {width, height, mime_type, scale, source}}.\n"
            "- mode='screenshot_window': Capture a specific window's current "
            "on-screen rect. Returns an image.\n"
            "- mode='screenshot_region': Capture an arbitrary screen region. "
            "Coordinates are virtual-desktop space (0,0 = primary monitor "
            "top-left; negative for left monitors) in physical pixels.\n\n"
            "Image options (screenshot modes only):\n"
            "- max_width: cap the encoded image width in pixels. Default "
            "1600 for screenshot/screenshot_window, 0 (no cap) for "
            "screenshot_region — to read small text, crop a region (native "
            "resolution) instead of scaling the whole screen down. 0 = "
            "never downscale.\n"
            "- image_format: 'png' (default, lossless — best for UI text) or "
            "'jpeg' (smaller for photo-heavy content).\n"
            "- quality: JPEG quality 1-100 (default 85, ignored for png).\n"
            "Click coordinates always use the source (virtual-desktop) "
            "space, not the downscaled image pixels.\n\n"
            "Returns elapsed_ms (wall time of the call) alongside the payload, "
            "except for list-valued find/children results whose shape stays a "
            "bare JSON array."
        ),
        annotations=_RO,
    )
    @_keep_error_text
    @_timed
    def observe(
        window_id: str | None = None,
        mode: ObserveMode = "tree",
        ref: str | None = None,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        max_depth: int | None = None,
        max_elements: int | None = None,
        include_offscreen: bool = False,
        left: int | None = None,
        top: int | None = None,
        width: int | None = None,
        height: int | None = None,
        max_width: int | None = None,
        image_format: ImageFormat = "png",
        quality: int = 85,
    ) -> list[TextContent | ImageContent]:
        _require(f"observe mode={mode!r}", _OBSERVE_REQUIRES[mode], locals())
        mw = max_width if max_width is not None else 0
        if mode == "screenshot":
            if max_width is None:
                mw = _DEFAULT_MAX_WIDTH
            return _image(
                _d().screenshot(None, max_width=mw, image_format=image_format, quality=quality)
            )
        elif mode == "screenshot_window":
            assert window_id is not None
            if max_width is None:
                mw = _DEFAULT_MAX_WIDTH
            return _image(
                _window(window_id).screenshot(
                    max_width=mw, image_format=image_format, quality=quality
                )
            )
        elif mode == "screenshot_region":
            assert left is not None and top is not None
            assert width is not None and height is not None
            return _image(
                _d().screenshot(
                    Rect(left, top, width, height),
                    max_width=mw,
                    image_format=image_format,
                    quality=quality,
                )
            )
        elif mode == "find":
            assert window_id is not None
            w = _window(window_id)
            depth = _FIND_MAX_DEPTH if max_depth is None else max_depth
            budget = _FIND_MAX_ELEMENTS if max_elements is None else max_elements
            els = w.find_all(
                role=role,
                name=name,
                automation_id=automation_id,
                max_depth=depth,
                max_elements=budget,
                include_offscreen=include_offscreen,
            )
            return _text([e.element.to_dict() for e in els[:budget]])
        elif mode == "children":
            assert window_id is not None and ref is not None
            el = _d().state.get_element(ref)
            kids = ElementHandle(_window(window_id), el).children()
            return _text([k.element.to_dict() for k in kids])
        elif mode == "info":
            assert ref is not None
            return _text(_d().state.get_element(ref).to_dict())
        else:
            assert window_id is not None
            return _text(
                _window(window_id).observe(
                    max_depth=_TREE_MAX_DEPTH if max_depth is None else max_depth,
                    max_elements=_TREE_MAX_ELEMENTS if max_elements is None else max_elements,
                    include_offscreen=include_offscreen,
                )
            )

    @server.tool(
        description=(
            "Perform a single atomic action on the desktop.\n\n"
            "SELF-VERIFIED — ok=false means the action was delivered but the "
            "expected effect was NOT observed, instead of a silent false "
            "success:\n"
            "- Element actions (click_element, set_value, toggle, select, "
            "expand, collapse) re-read the UIA tree afterwards: set_value "
            "reads the value back, toggle requires a state change, "
            "select/expand/collapse require the target state. "
            "click_element on an editable field additionally checks that "
            "keyboard focus moved to it (or a descendant) — a click that "
            "fails to transfer focus is reported ok=false instead of "
            "passing silently. verification reports {performed, passed, "
            "detail, before, after}.\n"
            "- Input actions (type_text, keypress, hotkey, click, ...) "
            "accept an optional window_id as the INTENDED target: if neither "
            "that window nor a dialog it owns is foreground, the input is refused with "
            "ok=false (this catches focus-steal bugs). The response always "
            "reports delivered_to: the window that actually has focus plus "
            "its focused control (role/name/automation_id and a value "
            "preview), so a text field that is not the one you meant shows "
            "up immediately.\n"
            "- type_text additionally reads the focused control's value back "
            "(when the control exposes one): the typed lines must appear in "
            "it, otherwise verification.passed is false and ok=false. The "
            "readback is retried briefly (UIA value lags the last keystroke) "
            "and markdown list auto-continuation is handled: if the editor "
            "inserted a '- ' after Enter, the typed line's own marker is "
            "dropped so the result is not '- - item'.\n"
            "- The response carries elapsed_ms (wall time of the call).\n\n"
            "Element actions (require window_id + ref):\n"
            "- action='click_element': Click an element by ref\n"
            "- action='set_value': Set an editable element's value (param: value)\n"
            "- action='get_value': Read an editable element's value\n"
            "- action='toggle': Toggle a checkbox/radio\n"
            "- action='select': Select a list/tree item\n"
            "- action='expand': Expand a collapsible element\n"
            "- action='collapse': Collapse an expanded element\n\n"
            "Input actions (operate on focused window; optional window_id "
            "verifies the target):\n"
            "- action='type_text': Type text into focused control (param: "
            "text). '\\n' presses Enter (multi-line text works in one call) "
            "and '\\t' presses Tab\n"
            "- action='keypress': Press a key or chord, e.g. 'enter', 'ctrl+s', "
            "'backspace', 'win+d', 'ctrl++', 'num5', 'f13' "
            "(param: key)\n"
            "- action='hotkey': Press keys together (param: keys list, e.g. "
            "['ctrl','shift','s'])\n"
            "- action='click': Click at screen coordinates (params: x, y, "
            "optional button)\n"
            "- action='double_click': Double-click at coordinates (params: x, y)\n"
            "- action='right_click': Right-click at coordinates (params: x, y)\n"
            "- action='scroll': Scroll at position (params: x, y, optional dx, dy; "
            "dy>0 scrolls up, dx>0 right)\n"
            "- action='drag': Drag from one point to another (params: start_x, "
            "start_y, end_x, end_y, optional button)"
        ),
        annotations=_WR,
    )
    @_keep_error_text
    @_timed
    def act(
        action: ActAction,
        window_id: str | None = None,
        ref: str | None = None,
        value: str | None = None,
        text: str | None = None,
        key: str | None = None,
        keys: list[str] | None = None,
        x: int | None = None,
        y: int | None = None,
        button: MouseButton = "left",
        dx: int = 0,
        dy: int = 0,
        start_x: int | None = None,
        start_y: int | None = None,
        end_x: int | None = None,
        end_y: int | None = None,
    ) -> list[TextContent | ImageContent]:
        _require(f"act action={action!r}", _ACT_REQUIRES[action], locals())
        d = _d()
        if action in ("click_element", "set_value", "toggle", "select", "expand", "collapse"):
            assert window_id is not None and ref is not None
            w = _window(window_id)
            el = d.state.get_element(ref)
            return _text(w.verified_element_action(action, ElementHandle(w, el), value=value))
        elif action == "get_value":
            assert window_id is not None and ref is not None
            el = d.state.get_element(ref)
            val = ElementHandle(_window(window_id), el).get_value()
            return _text({"ok": True, "ref": ref, "value": val})
        elif action in (
            "type_text",
            "keypress",
            "hotkey",
            "click",
            "double_click",
            "right_click",
            "scroll",
            "drag",
        ):
            # Input events are delivered to whatever window has focus, which
            # is frequently NOT the window the caller intends (log windows,
            # launchers and IME popups steal focus). When the caller passes
            # window_id on an input action, treat it as the intended target
            # and fail fast if it would not receive the input.
            focus = d.focus_snapshot()
            if window_id is not None and not d.receives_input_for(
                window_id, focus["window_id"] if focus else None
            ):
                return _text(
                    {
                        "ok": False,
                        "action": action,
                        "error": (
                            f"window {window_id} is NOT the foreground window, so the "
                            "input would be delivered to "
                            f"{(focus or {}).get('title', 'no active window')!r}; "
                            "re-activate the target window (activate_window) and retry, "
                            "or drop window_id"
                        ),
                        "foreground": focus,
                    }
                )
            verification: dict[str, Any] | None = None
            if action == "type_text":
                assert text is not None
                verification = d.type_text_with_readback(text)
            elif action == "keypress":
                assert key is not None
                d.press_key(key)
            elif action == "hotkey":
                assert keys is not None
                d.hotkey(*keys)
            elif action == "click":
                assert x is not None and y is not None
                d.click(x, y, button=button)
            elif action == "double_click":
                assert x is not None and y is not None
                d.double_click(x, y)
            elif action == "right_click":
                assert x is not None and y is not None
                d.right_click(x, y)
            elif action == "scroll":
                assert x is not None and y is not None
                d.scroll(x, y, dx=dx, dy=dy)
            elif action == "drag":
                assert (
                    start_x is not None
                    and start_y is not None
                    and end_x is not None
                    and end_y is not None
                )
                d.drag(Point(start_x, start_y), Point(end_x, end_y), button=button)
            payload: dict[str, Any] = {"ok": True, "action": action, "delivered_to": focus}
            # Only the window identity decides "focus changed": typing
            # legitimately rewrites the focused control's value.
            after = d.focus_snapshot()
            if (after or {}).get("window_id") != (focus or {}).get("window_id"):
                payload["focus_changed_to"] = after
            if verification is not None:
                payload["verification"] = verification
                if verification["performed"] and not verification["passed"]:
                    payload["ok"] = False
            return _text(payload)
        else:
            raise ValueError(f"Unknown action: {action!r}")

    @server.tool(
        description=(
            "Execute a sequence of known UI actions in one call.\n\n"
            "'steps' is a JSON array (a JSON-encoded string of the array is "
            "also accepted). Each step is an object with 'action' and "
            "action-specific "
            "params. Supported actions: click_element, set_value, get_value, "
            "toggle, select, expand, collapse, type_text, keypress, hotkey, "
            "click, double_click, right_click, scroll, drag, wait_for_element, "
            "wait_for_hidden, wait_for_enabled, wait_for_state, "
            "wait_for_state_change, wait_for_value, wait_for_stable, "
            "wait_for_active, screenshot, observe, verify_value, verify_state, "
            "verify_visible.\n\n"
            "Optional 'verify' (value/state/visible/focus) on element "
            "actions runs a post-action check; verify='focus' (click_element "
            "only) confirms keyboard focus landed on the clicked element or "
            "a descendant. 'on_error' controls failure handling: "
            "stop (default), continue, or abort.\n\n"
            "Wait steps (wait_for_*) are self-verifying: when the condition "
            "is not met within the timeout the step is marked failed (with "
            "an error naming the unmet condition) instead of returning a "
            "'successful' wait whose result was false.\n\n"
            "Dynamic refs: an element action or wait_for_element step may "
            "declare 'as': 'name' to capture its element's ref; later steps "
            "reference it as 'ref': '$name' — this is how you act on UI "
            "created by an earlier step (dialogs opened mid-batch) in ONE "
            "call.\n\n"
            "Batch-level params: auto_verify (default false — element "
            "actions run the same readback verification as act and fail on "
            "mismatch), verify_focus (default true — input steps fail unless "
            "this window or a dialog it owns is foreground; auto-activates "
            "once on focus loss before failing), capture_reuse (default true — one tree walk "
            "serves all step re-locations; the provider still verifies "
            "liveness), step_timeout (default 10s — per-step deadline), "
            "batch_timeout (default 60s — total batch deadline).\n\n"
            "Unknown step keys fail validation (nothing runs). type_text "
            "steps read the focused control back like act and accept multi-line text ('\\n' presses Enter, "
            "'\\t' presses Tab), so a whole markdown body can be typed in one "
            "step; for fields that expose a value pattern prefer set_value "
            "(one call, no keystrokes, read back by verify_value).\n\n"
            "Returns per-step status (success/failed/verification_failed/"
            "skipped), action_ok, verification results, delivered_to for "
            "input steps, elapsed_ms per step, and captured names. "
            "screenshot steps (max_width default 1600) return their image as "
            "an image block after the JSON; the step carries image_index."
        ),
        annotations=_WR,
    )
    @_keep_error_text
    @_timed
    def batch(
        window_id: str,
        steps: list[dict[str, Any]] | str,
        on_error: OnError = "stop",
        auto_verify: bool = False,
        verify_focus: bool = True,
        capture_reuse: bool = True,
        step_timeout: float = 10.0,
        batch_timeout: float = 60.0,
    ) -> list[TextContent | ImageContent]:
        parsed = [
            {"max_width": _DEFAULT_MAX_WIDTH, **s} if s.get("action") == "screenshot" else s
            for s in _parse_steps(steps)
        ]
        return _batch_content(
            _window(window_id).batch(
                parsed,
                on_error=on_error,
                auto_verify=auto_verify,
                verify_focus=verify_focus,
                capture_reuse=capture_reuse,
                step_timeout=step_timeout,
                batch_timeout=batch_timeout,
            )
        )

    @server.tool(
        description=(
            "Wait for a UI condition to be met.\n\n"
            "Conditions:\n"
            "- condition='element': Wait until an element matching "
            "role/name/automation_id appears. Searches as deep as "
            "observe mode='find' (max_depth/max_elements override). An "
            "element that exists but is scrolled out of view counts as "
            "appeared (pass include_offscreen=false to require on-screen "
            "visibility); when the match is offscreen the returned element "
            "carries offscreen: true — scroll it into view before acting. "
            "Returns the element or raises on timeout.\n"
            "- condition='hidden': Wait until the element (by ref) disappears "
            "or goes offscreen. Returns {hidden: bool}.\n"
            "- condition='enabled': Wait until the element (by ref) becomes "
            "enabled. Returns {enabled: bool}.\n"
            "- condition='state': Wait until the element (by ref) has the "
            "given state. Requires param 'state'. Returns {has_state: bool}.\n"
            "- condition='state_change': Wait until the element transitions "
            "from from_state to to_state. Requires params 'from_state' and "
            "'to_state'. Returns {transitioned: bool}.\n"
            "- condition='value': Wait until the element's value equals "
            "expected. Requires param 'expected'. Returns {value_matches: bool}.\n"
            "- condition='stable': Wait until the window's UI stops changing "
            "for 'settle' seconds. Returns {stable: bool}.\n"
            "- condition='active': Wait until the window becomes foreground. "
            "Returns {active: bool}.\n"
            "- condition='window': Wait until a window whose title contains "
            "'title' appears. Returns window info or error on timeout.\n"
            "- condition='window_closed': Wait until a window is closed. "
            "Returns {closed: bool}.\n\n"
            "All conditions accept timeout (default 10s) and interval "
            "(default 0.25s) params."
        ),
        annotations=_RO,
    )
    @_keep_error_text
    @_timed
    def wait(
        condition: WaitCondition,
        window_id: str | None = None,
        ref: str | None = None,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        state: str | None = None,
        from_state: str | None = None,
        to_state: str | None = None,
        expected: str | None = None,
        title: str | None = None,
        timeout: float = 10.0,
        interval: float = 0.25,
        settle: float = 0.5,
        max_depth: int | None = None,
        max_elements: int | None = None,
        include_offscreen: bool = True,
    ) -> list[TextContent | ImageContent]:
        _require(f"wait condition={condition!r}", _WAIT_REQUIRES[condition], locals())
        d = _d()
        if condition == "element":
            assert window_id is not None
            handle = _window(window_id).wait_for_element(
                role=role,
                name=name,
                automation_id=automation_id,
                timeout=timeout,
                interval=interval,
                max_depth=_FIND_MAX_DEPTH if max_depth is None else max_depth,
                max_elements=_FIND_MAX_ELEMENTS if max_elements is None else max_elements,
                include_offscreen=include_offscreen,
            )
            return _text(handle.element.to_dict())
        elif condition == "hidden":
            assert window_id is not None and ref is not None
            el = d.state.get_element(ref)
            w = _window(window_id)
            ok = w.wait_for_hidden(ElementHandle(w, el), timeout=timeout, interval=interval)
            return _text({"ref": ref, "hidden": ok})
        elif condition == "enabled":
            assert window_id is not None and ref is not None
            el = d.state.get_element(ref)
            w = _window(window_id)
            ok = w.wait_for_enabled(ElementHandle(w, el), timeout=timeout, interval=interval)
            return _text({"ref": ref, "enabled": ok})
        elif condition == "state":
            assert window_id is not None and ref is not None and state is not None
            el = d.state.get_element(ref)
            w = _window(window_id)
            ok = w.wait_for_state(ElementHandle(w, el), state, timeout=timeout, interval=interval)
            return _text({"ref": ref, "has_state": ok})
        elif condition == "state_change":
            assert (
                window_id is not None
                and ref is not None
                and from_state is not None
                and to_state is not None
            )
            el = d.state.get_element(ref)
            w = _window(window_id)
            ok = w.wait_for_state_change(
                ElementHandle(w, el),
                from_state,
                to_state,
                timeout=timeout,
                interval=interval,
            )
            return _text({"ref": ref, "transitioned": ok})
        elif condition == "value":
            assert window_id is not None and ref is not None and expected is not None
            el = d.state.get_element(ref)
            w = _window(window_id)
            ok = w.wait_for_value(
                ElementHandle(w, el), expected, timeout=timeout, interval=interval
            )
            return _text({"ref": ref, "value_matches": ok})
        elif condition == "stable":
            assert window_id is not None
            ok = _window(window_id).wait_for_stable(
                timeout=timeout, interval=interval, settle=settle
            )
            return _text({"window_id": window_id, "stable": ok})
        elif condition == "active":
            assert window_id is not None
            ok = _window(window_id).wait_for_active(timeout=timeout, interval=interval)
            return _text({"window_id": window_id, "active": ok})
        elif condition == "window":
            assert title is not None
            from python_computer_use.providers.base import WaitTimeout

            try:
                w = d.wait_for_window(title, timeout=timeout)
            except WaitTimeout as exc:
                return _text({"error": str(exc)})
            return _text(_win_dict(w))
        elif condition == "window_closed":
            assert window_id is not None
            ok = d.wait_for_window_closed(window_id, timeout=timeout)
            return _text({"window_id": window_id, "closed": ok})
        else:
            raise ValueError(f"Unknown wait condition: {condition!r}")

    @server.tool(
        description=(
            "Check expected UI state after an action.\n\n"
            "Checks:\n"
            "- check='value': Verify element's value equals expected. "
            "Requires ref and expected.\n"
            "- check='state': Verify element's states contain the given state. "
            "Requires ref and state.\n"
            "- check='visible': Verify element is visible (not offscreen). "
            "Requires ref.\n"
            "- check='focus': Verify keyboard focus is on the element or a "
            "descendant. Requires ref.\n\n"
            "Returns {verified: bool}."
        ),
        annotations=_RO,
    )
    @_keep_error_text
    @_timed
    def verify(
        check: VerifyCheck,
        window_id: str,
        ref: str,
        expected: str | None = None,
        state: str | None = None,
    ) -> list[TextContent | ImageContent]:
        _require(f"verify check={check!r}", _VERIFY_REQUIRES[check], locals())
        el = _d().state.get_element(ref)
        w = _window(window_id)
        handle = ElementHandle(w, el)
        if check == "value":
            assert expected is not None
            ok = w.verify_value(handle, expected)
        elif check == "state":
            assert state is not None
            ok = w.verify_state(handle, state)
        elif check == "visible":
            ok = w.verify_visible(handle)
        elif check == "focus":
            ok = w.verify_focus(handle)
        else:
            raise ValueError(f"Unknown verify check: {check!r}")
        return _text({"ref": ref, "verified": ok})

    return server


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
