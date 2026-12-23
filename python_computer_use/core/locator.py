from __future__ import annotations

from python_computer_use.core.types import Element

# Search budget for targeted lookups (MCP find, wait_for_element) and the
# fallback when a default-budget walk is truncated: browser pages bury their
# fields far below the window chrome.
DEEP_MAX_DEPTH, DEEP_MAX_ELEMENTS = 20, 3000


class Locator:
    """Query a snapshot's elements by role / name / automation_id / parent."""

    def __init__(self, elements: list[Element]) -> None:
        self._elements = elements

    def find(
        self,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        parent_ref: str | None = None,
        enabled: bool | None = None,
    ) -> list[Element]:
        results = []
        for el in self._elements:
            if role is not None and el.role != role:
                continue
            if name is not None and el.name != name:
                continue
            if automation_id is not None and el.automation_id != automation_id:
                continue
            if parent_ref is not None and el.parent_ref != parent_ref:
                continue
            if enabled is not None and el.enabled != enabled:
                continue
            results.append(el)
        return results

    def find_one(
        self,
        *,
        role: str | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        parent_ref: str | None = None,
        enabled: bool | None = None,
    ) -> Element:
        matches = self.find(
            role=role,
            name=name,
            automation_id=automation_id,
            parent_ref=parent_ref,
            enabled=enabled,
        )
        if not matches:
            raise LookupError(
                f"No element matching role={role!r} name={name!r} automation_id={automation_id!r}"
            )
        if len(matches) > 1:
            raise LookupError(
                f"Ambiguous locator: {len(matches)} elements match role={role!r} name={name!r}"
            )
        return matches[0]
