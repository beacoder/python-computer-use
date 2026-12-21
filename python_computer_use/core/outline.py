"""Compact text view of an element tree, for agents that pay per token."""

from __future__ import annotations

import json
from typing import Any

# Roles a user can act on; other elements count only if they expose an action pattern.
INTERACTIVE_ROLES = frozenset(
    {
        "button",
        "checkbox",
        "combobox",
        "dataitem",
        "document",
        "edit",
        "headeritem",
        "hyperlink",
        "listitem",
        "menuitem",
        "radiobutton",
        "slider",
        "spinner",
        "splitbutton",
        "tabitem",
        "treeitem",
    }
)
_ACTION_PATTERNS = frozenset({"invoke", "value", "toggle", "selection_item", "expand_collapse"})
_VALUE_CHARS = 60


def is_interactive(el: dict[str, Any]) -> bool:
    return el.get("role") in INTERACTIVE_ROLES or bool(
        _ACTION_PATTERNS & set(el.get("patterns") or ())
    )


def filter_interactive(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Interactive elements plus the root, in tree order."""
    return [e for i, e in enumerate(elements) if i == 0 or is_interactive(e)]


def _quote(text: str) -> str:
    # Escapes quotes and newlines, so UI text cannot fake extra element lines.
    return json.dumps(text, ensure_ascii=False)


def _line(el: dict[str, Any]) -> str:
    parts = [el["role"]]
    if el.get("name"):
        parts.append(_quote(el["name"]))
    parts.append(f"[{el['ref']}]")
    if el.get("automation_id"):
        parts.append(f"aid={el['automation_id']}")
    value = el.get("value")
    if value:
        if len(value) > _VALUE_CHARS:
            value = value[:_VALUE_CHARS] + "…"
        parts.append(f"value={_quote(value)}")
    parts.extend(el.get("states") or ())
    if not el.get("enabled", True):
        parts.append("disabled")
    if el.get("offscreen"):
        parts.append("offscreen")
    return " ".join(parts)


def render_outline(elements: list[dict[str, Any]], *, interactive_only: bool = False) -> str:
    """One line per element, indented under its nearest shown ancestor."""
    parent = {e["ref"]: e.get("parent_ref") for e in elements}
    shown = filter_interactive(elements) if interactive_only else elements
    shown_refs = {e["ref"] for e in shown}
    lines = []
    for el in shown:
        depth, ref, seen = 0, parent.get(el["ref"]), set()
        while ref is not None and ref not in seen:
            seen.add(ref)
            if ref in shown_refs:
                depth += 1
            ref = parent.get(ref)
        lines.append("  " * depth + _line(el))
    return "\n".join(lines)
