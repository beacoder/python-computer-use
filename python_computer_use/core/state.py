from __future__ import annotations

import itertools
import time
from collections.abc import Callable

from python_computer_use.core.types import Element, Snapshot


class StateManager:
    """Assigns refs, tracks snapshots, and detects stale refs.

    A ref is only valid within the snapshot that created it. Before acting,
    callers must resolve the ref through `resolve`, which re-locates the
    element by identity against a fresh tree capture.
    """

    def __init__(self) -> None:
        self._snapshots: dict[str, Snapshot] = {}
        self._snapshot_counter = itertools.count(1)
        self._ref_counter = itertools.count(1)

    def new_snapshot(self, window_id: str, elements: list[Element]) -> Snapshot:
        snapshot_id = f"snap_{next(self._snapshot_counter):04d}"
        for e in elements:
            e.ref = f"e{next(self._ref_counter)}"
        snap = Snapshot(snapshot_id=snapshot_id, window_id=window_id, elements=elements)
        self._snapshots[snapshot_id] = snap
        return snap

    def get_snapshot(self, snapshot_id: str) -> Snapshot:
        try:
            return self._snapshots[snapshot_id]
        except KeyError:
            raise KeyError(f"Unknown snapshot: {snapshot_id}") from None

    def get_element(self, ref: str) -> Element:
        for snap in self._snapshots.values():
            el = snap.get(ref)
            if el is not None:
                return el
        raise KeyError(f"Unknown ref: {ref}")

    def resolve(
        self,
        ref: str,
        window_id: str,
        capture: Callable[[], list[Element]],
    ) -> Element:
        """Re-locate a ref against a fresh tree.

        `capture` is a zero-arg callable returning list[Element] for the
        window. Raises StaleRefError if the element can no longer be found.
        """
        from python_computer_use.providers.base import StaleRefError

        original = self.get_element(ref)
        fresh = capture()
        for el in fresh:
            if el.identity and el.identity == original.identity:
                return el
        raise StaleRefError(
            f"Ref {ref} ({original.role}/{original.name!r}) is stale: "
            "element no longer found in the window"
        )

    def prune(self, max_age: float = 300.0) -> None:
        now = time.time()
        expired = [sid for sid, snap in self._snapshots.items() if now - snap.created_at > max_age]
        for sid in expired:
            del self._snapshots[sid]
