"""UI Automation through comtypes: control types, cache requests, property reads, walks."""

from __future__ import annotations

import contextlib
import os
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from python_computer_use.core.types import Element, Rect
from python_computer_use.providers._common import identity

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
        identity=identity(props["role"], props["name"], props["aid"]),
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
