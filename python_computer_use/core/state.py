from __future__ import annotations

import itertools
import time
from collections.abc import Callable

from python_computer_use.core.types import Element, Snapshot

# Bounded in-memory history: a long-running MCP server must not accumulate
# snapshots forever. Both limits are enforced on every new_snapshot.
DEFAULT_MAX_SNAPSHOTS = 32
DEFAULT_MAX_AGE = 300.0


class StateManager:
    """Assigns refs, tracks snapshots, and detects stale refs.

    A ref is only valid within the snapshot that created it. Before acting,
    callers must resolve the ref through `resolve`, which re-locates the
    element by identity against a fresh tree capture.

    Snapshots are bounded: at most ``max_snapshots`` are kept, and any
    snapshot older than ``max_age`` seconds is expired automatically on
    every ``new_snapshot`` call (no external prune() needed). Ref lookups
    are O(1) via a direct ref -> (snapshot, element) index instead of a
    linear scan over all snapshots and their elements.
    """

    def __init__(
        self,
        *,
        max_snapshots: int = DEFAULT_MAX_SNAPSHOTS,
        max_age: float = DEFAULT_MAX_AGE,
    ) -> None:
        if max_snapshots < 1:
            raise ValueError(f"max_snapshots must be >= 1, got {max_snapshots}")
        if max_age <= 0:
            raise ValueError(f"max_age must be > 0, got {max_age}")
        self._max_snapshots = max_snapshots
        self._max_age = max_age
        self._snapshots: dict[str, Snapshot] = {}
        self._ref_index: dict[str, tuple[str, Element]] = {}
        self._pinned: set[str] = set()
        self._snapshot_counter = itertools.count(1)
        self._ref_counter = itertools.count(1)

    def new_snapshot(self, window_id: str, elements: list[Element]) -> Snapshot:
        self._expire()
        snapshot_id = f"snap_{next(self._snapshot_counter):04d}"
        for e in elements:
            e.ref = f"e{next(self._ref_counter)}"
        # Second pass: resolve the provider's transient parent links now that
        # every element in this batch has a real ref. Without this, parent_ref
        # would be empty and hierarchical navigation (Locator parent_ref
        # filter, get_children) would be broken.
        for e in elements:
            if e._parent is not None:
                e.parent_ref = e._parent.ref
            e._parent = None
        snap = Snapshot(snapshot_id=snapshot_id, window_id=window_id, elements=elements)
        self._snapshots[snapshot_id] = snap
        for e in elements:
            self._ref_index[e.ref] = (snapshot_id, e)
        self._evict_oldest()
        return snap

    def extend_snapshot(self, snapshot_id: str, elements: list[Element]) -> None:
        """Register more elements in an existing snapshot (refs assigned in place).

        Lets a batch register many single-element lookups without creating a
        snapshot per lookup, which would evict the caller's older snapshots.
        """
        snap = self._snapshots[snapshot_id]
        for e in elements:
            e.ref = f"e{next(self._ref_counter)}"
            e._parent = None
            snap.elements.append(e)
            self._ref_index[e.ref] = (snapshot_id, e)

    def get_snapshot(self, snapshot_id: str) -> Snapshot:
        try:
            return self._snapshots[snapshot_id]
        except KeyError:
            raise KeyError(f"Unknown snapshot: {snapshot_id}") from None

    def pin(self, snapshot_id: str) -> None:
        """Protect a snapshot from expiry until ``unpin``.

        Covers both count-based eviction and age-based expiry: without
        pinning, a long batch (over ``max_age``, or one that registers new
        snapshots via wait_for_element/observe) can drop the snapshot a
        later step still needs, which surfaces as a confusing mid-batch
        StaleRefError.
        """
        if snapshot_id in self._snapshots:
            self._pinned.add(snapshot_id)

    def unpin(self, snapshot_id: str) -> None:
        self._pinned.discard(snapshot_id)

    def snapshot_id_of(self, ref: str) -> str | None:
        """The snapshot that currently owns *ref*, or None if unknown."""
        hit = self._ref_index.get(ref)
        return hit[0] if hit else None

    def get_element(self, ref: str) -> Element:
        from python_computer_use.providers.base import StaleRefError

        hit = self._ref_index.get(ref)
        if hit is None:
            # A pruned or unknown ref is a stale ref, not a programming error:
            # callers (ElementHandle, MCP) expect StaleRefError to decide
            # whether to re-observe. A raw KeyError would surface as a crash.
            raise StaleRefError(f"Ref {ref} is unknown or its snapshot was pruned")
        snapshot_id, el = hit
        if snapshot_id not in self._snapshots:
            # Index entry outlived its snapshot (should not happen: eviction
            # removes both together) — treat as expired, not a crash.
            self._ref_index.pop(ref, None)
            raise StaleRefError(f"Ref {ref} expired: its snapshot was evicted")
        return el

    def resolve(
        self,
        ref: str,
        window_id: str,
        capture: Callable[[], list[Element]],
    ) -> Element:
        """Re-locate a ref against a fresh tree.

        `capture` is a zero-arg callable returning list[Element] for the
        window. Raises StaleRefError if the element can no longer be found.

        Among elements sharing the identity, the one with the original
        RuntimeId wins; several matches without it raise
        AmbiguousElementError instead of acting on the first one.
        """
        from python_computer_use.providers.base import AmbiguousElementError, StaleRefError

        original = self.get_element(ref)
        matches = self.match(ref, window_id, capture())
        if len(matches) > 1:
            raise AmbiguousElementError(
                f"Ref {ref} ({original.role}/{original.name!r}): {len(matches)} live elements "
                "match and none carries the original RuntimeId; re-observe and use a fresh ref"
            )
        if matches:
            # Keep the original ref: callers use it (e.g. as children's parent_ref).
            matches[0].ref = original.ref
            return matches[0]
        raise StaleRefError(
            f"Ref {ref} ({original.role}/{original.name!r}) is stale: "
            "element no longer found in the window"
        )

    def match(self, ref: str, window_id: str, elements: list[Element]) -> list[Element]:
        """Candidates for *ref* in *elements*: one = match, none = gone, several = ambiguous.

        Raises StaleRefError for an unknown ref or another window's ref.
        """
        from python_computer_use.providers.base import StaleRefError

        original = self.get_element(ref)
        if original.window_id and original.window_id != window_id:
            raise StaleRefError(
                f"Ref {ref} belongs to window {original.window_id!r}, not {window_id!r}"
            )
        matches = [el for el in elements if el.identity and el.identity == original.identity]
        if original.runtime_id:
            same = [el for el in matches if el.runtime_id == original.runtime_id]
            if same:
                return same[:1]
            if self._had_duplicates(ref, original):
                # A survivor may be a different one of the identical controls.
                return []
        return matches

    def _had_duplicates(self, ref: str, original: Element) -> bool:
        snap = self._snapshots[self._ref_index[ref][0]]
        same = [e for e in snap.elements if e.identity == original.identity]
        # Count distinct controls: a batch may register the same one repeatedly.
        return len({e.runtime_id for e in same}) > 1 if original.runtime_id else len(same) > 1

    def _expire(self, max_age: float | None = None) -> None:
        limit = self._max_age if max_age is None else max_age
        now = time.time()
        expired = [
            sid
            for sid, snap in self._snapshots.items()
            if sid not in self._pinned and now - snap.created_at > limit
        ]
        for sid in expired:
            self._drop(sid)

    def _evict_oldest(self) -> None:
        while len(self._snapshots) > self._max_snapshots:
            candidates = [sid for sid in self._snapshots if sid not in self._pinned]
            if not candidates:
                break
            oldest = min(candidates, key=lambda sid: self._snapshots[sid].created_at)
            self._drop(oldest)

    def _drop(self, snapshot_id: str) -> None:
        snap = self._snapshots.pop(snapshot_id, None)
        if snap is not None:
            for e in snap.elements:
                self._ref_index.pop(e.ref, None)
