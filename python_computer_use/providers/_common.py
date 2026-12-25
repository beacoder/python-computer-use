"""Code shared by the Windows and macOS providers. No OS APIs: testable anywhere.

The platform packages (``providers/windows``, ``providers/macos``) keep what
talks to the OS; everything that is the same on both lives here, so a fix to
locating, typing or screenshot encoding lands on both platforms at once.
"""

from __future__ import annotations

import abc
import contextlib
import io
import os
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from PIL import Image

from python_computer_use.core.types import MOUSE_METHODS, Element, Point, Rect, Screenshot
from python_computer_use.providers.base import (
    AmbiguousElementError,
    DesktopProvider,
    ElementNotFoundError,
    OutcomeUnknownError,
    ProviderError,
    SearchCapError,
)

# Wall-clock budgets. Large apps (Chrome) can have tens of thousands of
# accessibility nodes; a walk that outlives the MCP tool timeout surfaces as
# an opaque "Error executing tool". Stopping early and reporting ``truncated``
# is strictly more useful.
TREE_TIMEOUT_S = 20.0
# A healthy search finishes in ms; past 5s the tree is pathological, fail fast.
LOCATE_TIMEOUT_S = 5.0
# Bounded LRU of live nodes by (window, RuntimeId): re-locating a cached
# control skips the search; evicted on overflow or failed validation.
NODE_CACHE_MAX = 2048
# Pause after the Enter sent between typed lines (see type_lines): gives
# autocomplete / list-continuation handlers time to settle.
TYPE_LINE_DELAY_S = 0.02
# Max intermediate moves per drag.
DRAG_MAX_STEPS = 25
# Process ancestry depth searched for the hosting terminal.
ANCESTOR_LIMIT = 12


def identity(role: str, name: str, aid: str) -> tuple[str, str, str]:
    return (role, name, aid)


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def uses_messages(method: str) -> bool:
    """True for "message" (posted messages), False for "input" (real input)."""
    if method not in MOUSE_METHODS:
        raise ProviderError(f"unknown mouse method {method!r} (input|message)")
    return method == "message"


def process_name(pid: int) -> str:
    try:
        import psutil

        return psutil.Process(pid).name()
    except Exception:
        return ""


def ancestor_pids() -> list[int]:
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
        for _ in range(ANCESTOR_LIMIT):
            if proc is None or proc.pid in pids:
                break
            pids.append(proc.pid)
            proc = proc.parent()
    except Exception:
        pass
    return pids


def drag_points(start: Point, end: Point) -> list[Point]:
    """Intermediate cursor positions for a drag (apps only start a drag after a move)."""
    steps = min(max(abs(end.x - start.x), abs(end.y - start.y)), DRAG_MAX_STEPS)
    return [
        Point(start.x + (end.x - start.x) * i // steps, start.y + (end.y - start.y) * i // steps)
        for i in range(1, steps)
    ]


def _partly_sent(exc: ProviderError) -> OutcomeUnknownError:
    return OutcomeUnknownError(f"input stopped after part of it was sent: {exc}")


@contextlib.contextmanager
def input_already_sent() -> Iterator[None]:
    """Wrap input that follows events already sent (a button or key down).

    A ``ProviderError`` inside means part of the input reached the app, so it
    is re-raised as ``outcome_unknown``.
    """
    try:
        yield
    except OutcomeUnknownError:
        raise
    except ProviderError as exc:
        raise _partly_sent(exc) from exc


def send_in_order(sends: Iterable[Callable[[], None]]) -> None:
    """Run input sends in order; a failure after one went out is ``outcome_unknown``.

    The earlier events already reached the app (typed text, an Enter, a key
    still down), so the caller must observe instead of sending it all again.
    """
    done = False
    for send in sends:
        try:
            send()
        except ProviderError:
            if not done:
                raise
            with input_already_sent():
                raise
        done = True


def type_lines(
    text: str,
    *,
    press_enter: Callable[[], None],
    type_line: Callable[[str], None],
    focused_control: Callable[[], dict[str, Any] | None],
) -> str:
    """Type *text* line by line; returns the text actually typed.

    Newlines cannot travel as Unicode key events (most controls ignore
    U+000A/U+000D), so lines are joined with a real Enter, paced so
    autocomplete popups (mention lists, list continuation) settle between
    them. Markdown editors auto-continue lists: Enter on a "- item" line
    inserts a fresh "- " before the cursor. That is detected via the focused
    control's value and the typed line's own marker dropped, or the result
    would be "- - item".
    """
    from python_computer_use.core.desktop import settled_last_line, strip_auto_list_marker

    lines = normalize_newlines(text).split("\n")
    typed: list[str] = []
    lagging = False  # the value never caught up once: stop waiting for it
    sent = False  # a failure after this is partial input, not a clean refusal
    try:
        for index, line in enumerate(lines):
            if index:
                press_enter()
                sent = True
                time.sleep(TYPE_LINE_DELAY_S)
                if line.lstrip().startswith(("-", "*", "+")) or re.match(
                    r"\d{1,3}[.)]\s", line.lstrip()
                ):
                    current_line = settled_last_line(
                        focused_control, typed[-1], retries=0 if lagging else 4
                    )
                    lagging = lagging or (current_line or "").rstrip() == typed[-1].rstrip()
                    if current_line is not None:
                        line = strip_auto_list_marker(line, current_line)
            typed.append(line)
            type_line(line)
            sent = sent or bool(line)
    except ProviderError:
        if not sent:
            raise
        with input_already_sent():
            raise
    return "\n".join(typed)


def capture_screenshot(
    region: Rect | None,
    *,
    max_width: int,
    image_format: str,
    quality: int,
    scale_from_image: bool = False,
) -> Screenshot:
    """Grab *region* (None = the whole virtual desktop) with mss and encode it.

    mss's ``monitors[0]`` is the bounding box of every monitor (including
    negative-coordinate areas); ``monitors[1]`` is only the primary and must
    NOT be used for the "whole screen" case. ``Screenshot.rect`` is the
    grabbed rect in desktop coordinates; ``scale`` is image width / rect
    width. With ``scale_from_image`` the native ratio comes from the image
    (macOS: rects are points, Retina images are pixels); otherwise rect and
    image share one unit (Windows: both physical pixels) and only a
    ``max_width`` downscale changes it.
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
    if max_width and img.width > max_width:
        height = max(1, round(img.height * max_width / img.width))
        img = img.resize((max_width, height), Image.Resampling.LANCZOS)
    # One division of the final width, so the value is bit-identical to what
    # each provider computed before the code was shared.
    if scale_from_image:
        scale = img.width / rect.width if rect.width else 1.0
    else:
        scale = img.width / src_width if img.width != src_width else 1.0
    buf = io.BytesIO()
    if fmt == "png":
        # Level 1: ~4x faster than the default 6; UI captures barely grow.
        img.save(buf, "PNG", compress_level=1)
        mime = "image/png"
    else:
        img.save(buf, "JPEG", quality=quality)
        mime = "image/jpeg"
    return Screenshot(png_bytes=buf.getvalue(), rect=rect, mime_type=mime, scale=scale)


def locate_result(
    matches: list[Any],
    hit_cap: bool,
    element: Element,
    *,
    max_elements: int,
    original: str = "RuntimeId",
) -> Any:
    """The single match of a re-locate walk, or the error that explains why not.

    Failing on ambiguity instead of returning the first match matters: a
    stale ref silently resolving to a different control is worse than an
    error, the agent would click the wrong button. A walk that stopped at its
    cap has not proven absence, so it says so. *original* names what the
    walk compared ("RuntimeId" on Windows, "identity" on macOS).
    """
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise AmbiguousElementError(
            f"{len(matches)}+ live elements match {element.role}/{element.name!r} "
            f"(aid={element.automation_id!r}) and none carries the original "
            f"{original}; refusing to guess which one was meant"
        )
    if hit_cap:
        raise SearchCapError(
            f"Element {element.role}/{element.name!r} not found within the "
            f"search cap ({max_elements} nodes / {LOCATE_TIMEOUT_S:.0f}s); "
            "it may exist deeper in the tree"
        )
    raise ElementNotFoundError(f"Element {element.role}/{element.name!r} no longer in tree")


class SharedProvider(DesktopProvider):
    """What the accessibility-tree providers do the same way.

    Subclasses supply the platform checks (``_node_alive``, ``_under_root``)
    and the uncached search (``_locate_uncached``); the node cache, the
    re-locate order, tree assembly and the derived input methods live here.
    """

    def __init__(self) -> None:
        self._node_cache: OrderedDict[tuple[str, tuple[int, ...]], Any] = OrderedDict()
        # window_id -> process name: fixed for the window the id stands for.
        self._names: dict[str, str] = {}

    # --- Node cache ---------------------------------------------------------

    def _cache_node(self, node: Any, element: Element) -> None:
        """Remember a live node under (window, RuntimeId): bounded LRU."""
        if not element.runtime_id:
            return
        key = (element.window_id, element.runtime_id)
        self._node_cache[key] = node
        self._node_cache.move_to_end(key)
        while len(self._node_cache) > NODE_CACHE_MAX:
            self._node_cache.popitem(last=False)

    def _drop_window(self, window_id: str) -> None:
        """Forget what is cached for a window that closed."""
        self._names.pop(window_id, None)
        for key in [k for k in self._node_cache if k[0] == window_id]:
            del self._node_cache[key]

    @abc.abstractmethod
    def _node_alive(self, node: Any, element: Element) -> bool:
        """A cached node is still *element* (RuntimeId, identity, non-empty rect)."""

    @abc.abstractmethod
    def _under_root(self, node: Any, root: Any) -> bool:
        """*node* is still inside *root*'s subtree."""

    @abc.abstractmethod
    def _locate_uncached(self, root: Any, element: Element) -> Any:
        """Search *root* for *element*; raises like ``locate_result``."""

    def _locate(self, root: Any, element: Element, *, for_action: bool = False) -> Any:
        """Re-locate *element*: the cached node when still valid, else a search.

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
        node = self._locate_uncached(root, element)
        self._cache_node(node, element)
        return node

    def _collect_tree(
        self, items: Iterable[tuple[Any, Any | None, Element | None]]
    ) -> list[Element]:
        """Elements of a walk yielding (node, parent node, element or None to skip).

        Caches every node and links each element to its parent object: refs
        don't exist yet (StateManager assigns them after the walk), so
        new_snapshot resolves ``_parent`` into ``parent_ref`` in a second pass.
        """
        elements: list[Element] = []
        by_node: dict[int, Element] = {}
        for node, parent, el in items:
            if el is None:
                continue
            elements.append(el)
            by_node[id(node)] = el
            self._cache_node(node, el)
            if parent is not None:
                parent_el = by_node.get(id(parent))
                if parent_el is not None:
                    el._parent = parent_el
        return elements

    def _process_name_for(self, window_id: str, pid: int, lookup: Callable[[int], str]) -> str:
        """Process name of a registered window, looked up once per window id."""
        name = self._names.get(window_id)
        if name is None:
            name = lookup(pid)
            if name:  # "" = lookup failed (exiting, access denied): retry next time
                self._names[window_id] = name
        return name

    # --- Input derived from the primitives -------------------------------------

    def right_click(self, x: int, y: int, *, method: str = "input") -> None:
        self.click(x, y, button="right", method=method)

    def hotkey(self, *keys: str) -> None:
        # press_key already parses "ctrl+s"; joining keeps one code path for
        # modifier ordering and release order.
        if not keys:
            raise ProviderError("hotkey() requires at least one key")
        self.press_key("+".join(keys))
