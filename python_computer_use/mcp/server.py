from __future__ import annotations

import asyncio
import base64
import collections
import concurrent.futures
import functools
import itertools
import json
import sys
import threading
import time
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ImageContent, TextContent, ToolAnnotations

from python_computer_use.core.batch import (
    VALIDATION_RECOVERY_HINT,
    validate_options,
    validate_steps,
)
from python_computer_use.core.desktop import (
    DEEP_MAX_DEPTH,
    DEEP_MAX_ELEMENTS,
    Desktop,
    ElementHandle,
    Window,
)
from python_computer_use.core.errors import describe
from python_computer_use.core.types import Point, Rect, Screenshot, WindowInfo
from python_computer_use.providers.base import ElementNotFoundError, WindowNotFoundError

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
    "scroll_into_view",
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
TreeFormat = Literal["json", "outline"]
MouseButton = Literal["left", "right", "middle"]
MouseMethod = Literal["input", "message"]
CoordinateSpace = Literal["desktop", "image"]
OnError = Literal["stop", "continue", "abort"]
FocusPolicy = Literal["activate", "require", "ignore"]


# Required parameters per mode/action, checked at the top of each tool.
# The asserts left in the branches only narrow types for pyright.
_MOUSE_ACTIONS = frozenset({"click", "double_click", "right_click", "scroll", "drag"})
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
    "scroll_into_view": _EL,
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


_DRAG_COORDS = ("start_x", "start_y", "end_x", "end_y")


def _resolve_image_coords(
    action: str,
    image_id: Any,
    coords: dict[str, Any],
    context: str = "",
) -> dict[str, int]:
    """Map a mouse action's image pixels to desktop coordinates (act and batch)."""
    prefix = f"step {context}: " if context else ""
    if not isinstance(action, str) or action not in _MOUSE_ACTIONS:
        raise ValueError(
            f"{prefix}coordinate_space='image' applies to mouse actions, not {action!r}"
        )
    if not isinstance(image_id, str) or not image_id:
        raise ValueError(f"{prefix}coordinate_space='image' requires image_id (a string)")
    names = _DRAG_COORDS if action == "drag" else ("x", "y")
    missing = [n for n in names if coords.get(n) is None]
    if missing:
        raise ValueError(f"{prefix}{action} requires {', '.join(missing)}")
    for n in names:
        v = coords[n]
        if not isinstance(v, int) or isinstance(v, bool):
            raise ValueError(f"{prefix}{n} must be an integer, got {v!r}")
    shot = _images.get(image_id)
    if shot is None:
        raise ValueError(f"{prefix}unknown or expired image_id {image_id!r}; take a new screenshot")
    try:
        if action == "drag":
            start = shot.to_desktop(coords["start_x"], coords["start_y"])
            end = shot.to_desktop(coords["end_x"], coords["end_y"])
            return {"start_x": start.x, "start_y": start.y, "end_x": end.x, "end_y": end.y}
        point = shot.to_desktop(coords["x"], coords["y"])
    except ValueError as e:
        raise ValueError(f"{prefix}{e}") from None
    return {"x": point.x, "y": point.y}


def _convert_image_steps(
    steps: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[int, dict[str, int]], dict[int, str]]:
    """Convert image-space batch steps; returns (steps, desktop coords by index, errors).

    ``coordinate_space`` and ``image_id`` are MCP-only and stripped here.
    """
    out: list[dict[str, Any]] = []
    converted: dict[int, dict[str, int]] = {}
    errors: dict[int, str] = {}
    for i, step in enumerate(steps):
        step_id = step.get("id")
        context = f"{i} (id {step_id!r})" if step_id is not None else str(i)
        new = {k: v for k, v in step.items() if k not in ("coordinate_space", "image_id")}
        out.append(new)
        space = step.get("coordinate_space")
        try:
            if "desktop_coordinates" in step:
                raise ValueError(
                    f"step {context}: desktop_coordinates is reported in the result, not an input"
                )
            if space is None or space == "desktop":
                if "image_id" in step:
                    raise ValueError(f"step {context}: image_id requires coordinate_space='image'")
                continue
            if space != "image":
                raise ValueError(
                    f"step {context}: coordinate_space must be 'desktop' or 'image', got {space!r}"
                )
            action = step.get("action", "")
            names = _DRAG_COORDS if action == "drag" else ("x", "y")
            coords = {n: step.get(n) for n in names}
            desktop = _resolve_image_coords(action, step.get("image_id"), coords, context)
        except ValueError as e:
            errors[i] = str(e)
            continue
        new.update(desktop)
        converted[i] = desktop
    return out, converted, errors


def _init_worker() -> None:
    """Initialize COM (STA) on the provider thread, where UIA is created and used."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED


# All tools run on this one thread: mcp 2.x would run each call on its own
# thread, interleaving input and sharing COM/state across threads.
_worker = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="pcu-provider", initializer=_init_worker
)


def _serialized(fn):
    """Run a sync tool on the provider thread; a cancelled call stops at its next poll."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        cancel = threading.Event()

        def job():
            try:
                desktop = _d()
            except Exception as exc:  # outside _keep_error_text: keep the cause readable
                raise ToolError(describe(exc)) from exc
            desktop.cancel_event = cancel
            try:
                return fn(*args, **kwargs)
            finally:
                desktop.cancel_event = None

        future = _worker.submit(job)
        try:
            return await asyncio.wrap_future(future)
        except asyncio.CancelledError:
            cancel.set()  # queued jobs are dropped by wrap_future; running ones stop
            raise

    return wrapper


def _keep_error_text(fn):
    """Re-raise as ToolError ``[code] Type: msg Next: hint``; mcp 2.x hides other errors."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(describe(exc)) from exc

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
python-computer-use exposes control of the local desktop to the \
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

**Recovery on failure:**
- Read `recovery_hint`, then re-observe and resume. A step with
  `has_side_effects: true` may have changed the UI, even if it failed:
  confirm its effect before running it again, and never re-run a send,
  submit or delete.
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


# Recent screenshots by image_id, for coordinate_space='image' (act and batch).
_images: collections.OrderedDict[str, Screenshot] = collections.OrderedDict()
_image_ids = itertools.count(1)
_MAX_IMAGES = 16


def _remember(shot: Screenshot) -> str:
    """Keep *shot* for coordinate_space='image'; returns its image_id."""
    image_id = f"img_{next(_image_ids)}"
    _images[image_id] = shot
    while len(_images) > _MAX_IMAGES:
        _images.popitem(last=False)
    return image_id


def _image_meta(shot: Screenshot) -> dict:
    """Remember *shot* and describe it; shared by observe and batch screenshots."""
    return {
        "image_id": _remember(shot),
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


def _image(shot: Screenshot) -> list[TextContent | ImageContent]:
    """Encode a screenshot as MCP content: the image plus a size/scale note.

    The note tells the model the image may have been downscaled (max_width)
    so it knows to crop a region when small text must be read, and where the
    image sits in the ``source`` (virtual-desktop) space. Also remembers the
    shot for ``coordinate_space='image'``.
    """
    meta = {"image": _image_meta(shot)}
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
        raise WindowNotFoundError(f"Unknown window_id: {window_id} ({exc})") from None


def _win_dict(i: WindowInfo) -> dict:
    """JSON view of an already-read WindowInfo (no re-read, which fails if it closed)."""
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

    Each such step gets ``image_index`` (position among the image blocks) and
    the same ``image`` metadata as an observe screenshot.
    """
    images: list[ImageContent] = []
    for step in result.get("results", []):
        data = step.pop("image", None)
        if data is not None:
            mime = step.pop("mime_type")
            shot = Screenshot(
                b"", Rect(**step.pop("rect")), mime_type=mime, scale=step.pop("scale")
            )
            step["image_index"] = len(images)
            step["image"] = _image_meta(shot)
            images.append(ImageContent(type="image", data=data, mime_type=mime))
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
    @_serialized
    @_keep_error_text
    @_timed
    def list_windows() -> list[TextContent | ImageContent]:
        return _text([_win_dict(i) for i in _d().provider.list_windows()])

    @server.tool(
        description=("Get the currently active (foreground) window."),
        annotations=_RO,
    )
    @_serialized
    @_keep_error_text
    @_timed
    def get_active_window() -> list[TextContent | ImageContent]:
        info = _d().provider.get_active_window()
        return _text(_win_dict(info) if info else None)

    @server.tool(
        description=(
            "Focus a window and verify it stays foreground.\n"
            "Returns {ok, window_id, active, attempts, foreground}; ok=false means focus did not land, and foreground names the window that has it.\n"
            "prefer_free_monitor (default true): on multi-monitor hosts, first move the window off the terminal's monitor; the result then carries monitor: {moved, monitor, detail?}."
        ),
        annotations=_FOCUS,
    )
    @_serialized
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
            "Inspect the UI. Modes:\n"
            "- tree (default): accessibility tree with snapshot_id and refs; truncated=true means part was not walked (use find). format='outline' = one text line per element (~4x smaller); interactive_only=true hides non-actionable elements.\n"
            "- find: {snapshot_id, count, truncated, elements} matching role/name/automation_id (exact) across the window; max_elements caps the search (3000), truncated=true means matches may be missing. Roles are normalized names ('edit', 'document', 'button', ...).\n"
            "- children: direct children of ref. info: stored record of ref.\n"
            "- screenshot (all monitors), screenshot_window, screenshot_region (left/top/width/height): image plus {image: {image_id, width, height, scale, source}}. max_width defaults to 1600 (regions: native); image_format png|jpeg; quality for jpeg.\n"
            "Coordinates: virtual-desktop physical pixels on Windows, points on macOS."
        ),
        annotations=_RO,
    )
    @_serialized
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
        interactive_only: bool = False,
        format: TreeFormat = "json",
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
            found = w.find_matches(
                role=role,
                name=name,
                automation_id=automation_id,
                max_depth=depth,
                max_elements=budget,
                include_offscreen=include_offscreen,
            )
            return _text(
                {
                    "snapshot_id": found["snapshot_id"],
                    "count": len(found["handles"]),
                    # True: the search stopped at its cap, so missing matches may exist.
                    "truncated": found["truncated"],
                    "elements": [h.element.to_dict() for h in found["handles"][:budget]],
                }
            )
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
                    interactive_only=interactive_only,
                    format=format,
                )
            )

    @server.tool(
        description=(
            "One action. ok=true means it was dispatched; verification.performed says whether the effect was also checked (ok=false if that check failed). Raw input other than type_text is not checked: verify or screenshot afterwards.\n"
            "Element actions (window_id + ref): click_element, set_value (value), get_value, toggle, select, expand, collapse, scroll_into_view. verification = {performed, passed, detail, before, after}; click_element on an editable field checks that focus landed in it.\n"
            "Input actions: type_text (text; \\n = Enter, \\t = Tab; read back when the field has a value), keypress (key, e.g. 'ctrl+s', 'enter'; macOS: 'cmd+s', win = Command), hotkey (keys list), click/double_click/right_click (x, y, button), scroll (x, y, dx, dy; dy>0 = up), drag (start_x, start_y, end_x, end_y, button).\n"
            "- window_id on input actions: refuse unless that window or its dialog is foreground.\n"
            "- Element actions wait up to timeout (5s) for a disabled target to enable and scroll offscreen targets into view (waited_ms, auto_scrolled).\n"
            "- Responses report delivered_to (focused window and control).\n"
            "- method: 'input' (default, real mouse) or 'message' (cursor stays; Chromium/WPF ignore it).\n"
            "- coordinate_space='image' + image_id (from a screenshot's metadata): mouse coordinates are pixels of that image; the response reports desktop_coordinates."
        ),
        annotations=_WR,
    )
    @_serialized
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
        method: MouseMethod = "input",
        coordinate_space: CoordinateSpace = "desktop",
        image_id: str | None = None,
        timeout: float = 5.0,
    ) -> list[TextContent | ImageContent]:
        _require(f"act action={action!r}", _ACT_REQUIRES[action], locals())
        d = _d()
        desktop_coords: dict[str, int] | None = None
        if coordinate_space != "image" and image_id is not None:
            raise ValueError("image_id requires coordinate_space='image'")
        if coordinate_space == "image":
            names = _DRAG_COORDS if action == "drag" else ("x", "y")
            given = {"x": x, "y": y, "start_x": start_x, "start_y": start_y}
            given |= {"end_x": end_x, "end_y": end_y}
            desktop_coords = _resolve_image_coords(action, image_id, {n: given[n] for n in names})
            if action == "drag":
                start_x = desktop_coords["start_x"]
                start_y = desktop_coords["start_y"]
                end_x = desktop_coords["end_x"]
                end_y = desktop_coords["end_y"]
            else:
                x = desktop_coords["x"]
                y = desktop_coords["y"]
        if action in (
            "click_element",
            "set_value",
            "toggle",
            "select",
            "expand",
            "collapse",
            "scroll_into_view",
        ):
            assert window_id is not None and ref is not None
            w = _window(window_id)
            el = d.state.get_element(ref)
            if timeout < 0:
                raise ValueError(f"timeout must be >= 0, got {timeout}")
            return _text(
                w.verified_element_action(action, ElementHandle(w, el), value=value, wait=timeout)
            )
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
                        "code": "not_foreground",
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
                d.click(x, y, button=button, method=method)
            elif action == "double_click":
                assert x is not None and y is not None
                d.double_click(x, y, method=method)
            elif action == "right_click":
                assert x is not None and y is not None
                d.right_click(x, y, method=method)
            elif action == "scroll":
                assert x is not None and y is not None
                d.scroll(x, y, dx=dx, dy=dy, method=method)
            elif action == "drag":
                assert (
                    start_x is not None
                    and start_y is not None
                    and end_x is not None
                    and end_y is not None
                )
                d.drag(Point(start_x, start_y), Point(end_x, end_y), button=button, method=method)
            payload: dict[str, Any] = {"ok": True, "action": action, "delivered_to": focus}
            if action in _MOUSE_ACTIONS:
                payload["method"] = method
            if desktop_coords is not None:
                payload["desktop_coordinates"] = desktop_coords
            # Only the window identity decides "focus changed": typing
            # legitimately rewrites the focused control's value.
            after = d.focus_snapshot()
            if (after or {}).get("window_id") != (focus or {}).get("window_id"):
                payload["focus_changed_to"] = after
            if verification is not None:
                payload["verification"] = verification
                if verification["performed"] and not verification["passed"]:
                    payload["ok"] = False
            else:
                payload["verification"] = {"performed": False, "passed": False}
            return _text(payload)
        else:
            raise ValueError(f"Unknown action: {action!r}")

    @server.tool(
        description=(
            "Run known steps in one call. steps = JSON array of {action, ...params}; unknown keys fail validation before anything runs.\n"
            "Actions: the act actions, wait_for_element/hidden/enabled/state/state_change/value/stable/active, screenshot, observe, verify_value/state/visible/focus, scroll_until.\n"
            "- Element steps take ref or locator {role, name, automation_id} and wait up to auto_wait (5s; per step: timeout) for the target to exist and be enabled; offscreen targets are scrolled into view.\n"
            "- optional: true = a failure is reported as optional_failed and does not stop the batch.\n"
            "- when: {exists: locator, timeout: 0.5} or '$name' runs the step only if the element appears / the capture exists; otherwise it is skipped (reason condition_not_met), not failed. Steps using a '$name' whose step was skipped or optional_failed are skipped (capture_unavailable). A guard that can't decide (search errors or cap) fails the step.\n"
            "- scroll_until: locator, container (ref; default the window), dy (-3; <0 = down; 0 if only dx is given), dx, max_scrolls (20), settle (0.2s), timeout (10s). Scrolls until the locator matches (for virtualized lists); fails not_found at the list end (end_reached). Also fails not_found at max_scrolls, timeout at its timeout, search_cap if the search was cut off; max_depth/max_elements set the search budget. Returns element, scrolls; supports 'as'. The view moves even on failure.\n"
            "- screenshot steps capture the batch window (max_width 1600). observe steps take format ('outline' is ~4x smaller) and interactive_only.\n"
            "- 'as': 'name' captures a step's element; later steps use ref '$name'.\n"
            "- Mouse steps take coordinate_space='image' + image_id like act; the step result reports desktop_coordinates. The image must come from an earlier call, not a screenshot step in this batch.\n"
            "- 'verify': value|state (with expected) or visible on element steps, wait_for_element and scroll_until; focus on click_element only. A wait that times out fails the step.\n"
            "- on_error: stop (default), continue, abort; steps not run are returned as skipped with a reason. Hitting batch_timeout gives status aborted.\n"
            "- focus_policy: activate (default; one auto-activate if this window isn't in front), require (fail instead of stealing focus), ignore. This checks the window, not the focused control (use a verify_focus step). The verify_focus option is a legacy alias: false = ignore.\n"
            "- auto_verify (false): act-style checks on element steps. capture_reuse (true). step_timeout 10s, batch_timeout 60s: soft limits; waits are cut to the time left and later steps are skipped, but a running action is not interrupted. step_timeout also caps each step's own timeout (waits, scroll_until): raise it for longer waits.\n"
            "Returns per-step status, action_ok, has_side_effects (true when a mutating action was dispatched or may have taken effect), verification, delivered_to, elapsed_ms; screenshot steps carry image_index (image blocks follow the JSON) and image metadata like observe. On failure, recovery_hint names the first failure and warns which side-effecting steps already ran."
        ),
        annotations=_WR,
    )
    @_serialized
    @_keep_error_text
    @_timed
    def batch(
        window_id: str,
        steps: list[dict[str, Any]] | str,
        on_error: OnError = "stop",
        auto_verify: bool = False,
        verify_focus: bool = True,
        focus_policy: FocusPolicy | None = None,
        capture_reuse: bool = True,
        step_timeout: float = 10.0,
        batch_timeout: float = 60.0,
        auto_wait: float = 5.0,
    ) -> list[TextContent | ImageContent]:
        parsed = [
            {"max_width": _DEFAULT_MAX_WIDTH, **s} if s.get("action") == "screenshot" else s
            for s in _parse_steps(steps)
        ]
        window = _window(window_id)
        parsed, converted, image_errors = _convert_image_steps(parsed)
        if image_errors:
            validate_options(on_error, step_timeout, batch_timeout, auto_wait, focus_policy)
            # Same shape as the core's validation failure, with its errors for the other steps.
            others = [
                e
                for e in validate_steps(parsed)
                if not any(e.startswith(f"step {i}:") for i in image_errors)
            ]
            return _text(
                {
                    "status": "failed",
                    "total_steps": len(parsed),
                    "completed_steps": 0,
                    "failed_steps": 0,
                    "results": [],
                    "validation_errors": [*image_errors.values(), *others],
                    "recovery_hint": VALIDATION_RECOVERY_HINT,
                }
            )
        result = window.batch(
            parsed,
            on_error=on_error,
            auto_verify=auto_verify,
            verify_focus=verify_focus,
            focus_policy=focus_policy,
            capture_reuse=capture_reuse,
            step_timeout=step_timeout,
            batch_timeout=batch_timeout,
            auto_wait=auto_wait,
        )
        for step_result in result.get("results", []):
            coords = converted.get(step_result.get("step"))
            if coords is not None and step_result.get("status") != "skipped":
                step_result["desktop_coordinates"] = coords
        return _batch_content(result)

    @server.tool(
        description=(
            "Wait for a condition (timeout 10s, interval 0.25s). Conditions:\n"
            "- element: role/name/automation_id appears (find-level depth; offscreen counts unless include_offscreen=false). Returns the element; errors on timeout.\n"
            "- hidden, enabled (ref): returns {hidden} / {enabled}.\n"
            "- state (ref, state), state_change (ref, from_state, to_state), value (ref, expected): returns {has_state} / {transitioned} / {value_matches}.\n"
            "- stable (settle seconds without UI change), active: returns {stable} / {active}.\n"
            "- window (title substring): window info, or {error} on timeout. window_closed: {closed}."
        ),
        annotations=_RO,
    )
    @_serialized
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
                w = d.wait_for_window(title, timeout=timeout, interval=interval)
            except WaitTimeout as exc:
                return _text({"error": str(exc), "code": "timeout"})
            return _text(_win_dict(w.info()))
        elif condition == "window_closed":
            assert window_id is not None
            ok = d.wait_for_window_closed(window_id, timeout=timeout, interval=interval)
            return _text({"window_id": window_id, "closed": ok})
        else:
            raise ValueError(f"Unknown wait condition: {condition!r}")

    @server.tool(
        description=(
            "Check an element once: value (expected), state (state), visible (not offscreen), focus (focus on it or a descendant). Returns {verified}; on failure also actual (value, states, offscreen or the focused control)."
        ),
        annotations=_RO,
    )
    @_serialized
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
        result = w.check(ElementHandle(w, el), check, expected if check == "value" else state)
        return _text({"ref": ref, **result})

    return server


def main() -> None:
    print(
        "\n"
        "[python-computer-use] This server exposes control of the local "
        "desktop (window focus, UI-tree reads, click/type) to the MCP client. "
        "Avoid sharing sensitive or personal information you do not want the "
        "client to see or act on."
        "\n",
        file=sys.stderr,
    )
    asyncio.run(build_server().run_stdio_async())


if __name__ == "__main__":
    main()
