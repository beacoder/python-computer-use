"""Regression tests: batch parent_ref, outcome_unknown, bounded sibling collection."""

from __future__ import annotations

import importlib
import sys
import unittest
from unittest import mock

from python_computer_use.core.desktop import Desktop
from python_computer_use.core.errors import describe, error_code
from python_computer_use.core.types import Element, Rect, TreeCapture
from python_computer_use.providers.base import (
    ElementNotFoundError,
    OutcomeUnknownError,
    ProviderError,
    StaleRefError,
)
from tests.test_core import FakeProvider


def _el(role, name, rid, left, parent=None):
    return Element(
        "",
        role,
        name,
        "",
        True,
        Rect(left, 10, 50, 20),
        None,
        "w2",
        (role, name, ""),
        runtime_id=(rid,),
        _parent=parent,
    )


class TwoToolbarsProvider(FakeProvider):
    """Window with toolbars A and B, each holding an "OK" button."""

    def __init__(self) -> None:
        super().__init__()
        self.clicked: list[int] = []

    def capture_tree(self, window_id, **kw):
        if window_id != "w2":
            return super().capture_tree(window_id, **kw)
        win = _el("window", "Excel", 1, 0)
        a = _el("group", "A", 2, 0, win)
        b = _el("group", "B", 3, 100, win)
        return TreeCapture(
            [win, a, b, _el("button", "OK", 4, 10, a), _el("button", "OK", 5, 110, b)], False
        )

    def click_element(self, element):
        self.clicked.append(element.runtime_id[0])


class ParentRefTests(unittest.TestCase):
    def setUp(self):
        self.provider = TwoToolbarsProvider()
        self.window = Desktop(self.provider).connect("Excel")
        snap = self.window.observe()
        self.group_b = next(e["ref"] for e in snap["elements"] if e["name"] == "B")

    def test_batch_locator_is_scoped_by_parent_ref(self):
        result = self.window.batch(
            [
                {
                    "action": "click_element",
                    "locator": {"role": "button", "name": "OK"},
                    "parent_ref": self.group_b,
                }
            ],
            focus_policy="ignore",
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.provider.clicked, [5])

    def test_batch_without_parent_ref_is_ambiguous(self):
        result = self.window.batch(
            [{"action": "click_element", "locator": {"role": "button", "name": "OK"}}],
            focus_policy="ignore",
        )
        self.assertNotEqual(result["status"], "success")
        self.assertEqual(self.provider.clicked, [])

    def test_batch_parent_ref_accepts_capture(self):
        result = self.window.batch(
            [
                {"action": "wait_for_element", "role": "group", "name": "B", "as": "tb"},
                {
                    "action": "click_element",
                    "locator": {"role": "button", "name": "OK"},
                    "parent_ref": "$tb",
                },
            ],
            focus_policy="ignore",
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.provider.clicked, [5])

    def test_batch_wait_for_element_uses_parent_ref(self):
        result = self.window.batch(
            [
                {"action": "wait_for_element", "role": "group", "name": "B", "as": "tb"},
                {"action": "wait_for_element", "role": "button", "name": "OK", "parent_ref": "$tb"},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["results"][1]["element"]["rect"]["left"], 110)

    def test_batch_wait_for_hidden_uses_parent_ref(self):
        result = self.window.batch(
            [
                {
                    "action": "wait_for_hidden",
                    "locator": {"role": "button", "name": "OK"},
                    "parent_ref": self.group_b,
                    "timeout": 0.2,
                }
            ],
        )
        # Scoped to one toolbar the locator resolves; the button just stays
        # visible, so the wait times out instead of reporting ambiguity.
        self.assertEqual(result["results"][0]["error_code"], "timeout")

    def test_find_and_find_all_use_parent_ref(self):
        handle = self.window.find(role="button", name="OK", parent_ref=self.group_b)
        self.assertEqual(handle.element.runtime_id, (5,))
        handles = self.window.find_all(role="button", parent_ref=self.group_b)
        self.assertEqual([h.element.runtime_id for h in handles], [(5,)])
        # The returned ref is registered and actionable.
        handle.click()
        self.assertEqual(self.provider.clicked, [5])

    def test_wait_for_element_uses_parent_ref(self):
        handle = self.window.wait_for_element(
            role="button", name="OK", parent_ref=self.group_b, timeout=1
        )
        self.assertEqual(handle.element.runtime_id, (5,))

    def test_wait_for_element_unknown_parent_fails_fast(self):
        with self.assertRaises(StaleRefError):
            self.window.wait_for_element(role="button", parent_ref="e9999", timeout=5)


class SameNameGroupsProvider(TwoToolbarsProvider):
    """Two groups share a name; ``drop_first`` closes the first one."""

    drop_first = False

    def capture_tree(self, window_id, **kw):
        if window_id != "w2":
            return super().capture_tree(window_id, **kw)
        win = _el("window", "Excel", 1, 0)
        g1 = _el("group", "G", 2, 0, win)
        g2 = _el("group", "G", 3, 100, win)
        els = [win, g1, g2, _el("button", "OK", 4, 10, g1), _el("button", "OK", 5, 110, g2)]
        if self.drop_first:
            els = [e for e in els if e.runtime_id[0] not in (2, 4)]
        return TreeCapture(els, False)


class ParentRefStaleTests(unittest.TestCase):
    def test_closed_parent_is_not_replaced_by_a_lookalike(self):
        provider = SameNameGroupsProvider()
        window = Desktop(provider).connect("Excel")
        first = next(e["ref"] for e in window.observe()["elements"] if e["name"] == "G")
        provider.drop_first = True
        with self.assertRaises(ProviderError):
            window.wait_for_element(role="button", name="OK", parent_ref=first, timeout=0.3)

    def test_parent_ref_from_another_window_is_stale(self):
        desktop = Desktop(TwoToolbarsProvider())
        window, other = desktop.connect("Excel"), desktop.connect("Notepad")
        ref = next(e["ref"] for e in other.observe()["elements"] if e["role"] == "edit")
        with self.assertRaisesRegex(StaleRefError, "belongs to window"):
            window.wait_for_element(role="button", parent_ref=ref, timeout=1)


class ScopedReads:
    """read_element/get_children over capture_tree, like the Windows provider."""

    reads = 0

    def _live(self, window_id):
        self.walks -= 1  # internal read, not a core-requested walk
        return self.capture_tree(window_id).elements

    def read_element(self, element):
        self.reads += 1
        live = self._live(element.window_id)
        same = [e for e in live if e.runtime_id == element.runtime_id]
        if same:
            return same[0]
        alike = [e for e in live if e.identity == element.identity]
        if len(alike) != 1:
            raise ElementNotFoundError("gone")
        return alike[0]  # a lookalike, as UIA FindAll may return

    def get_children(self, element, limit=None):
        self.calls.append(("get_children", element.identity))
        kids = [
            e
            for e in self._live(element.window_id)
            if e._parent is not None and e._parent.runtime_id == element.runtime_id
        ]
        for k in kids:
            k._parent, k.parent_ref = None, element.ref
        return kids[:limit]


class ScopedProvider(ScopedReads, TwoToolbarsProvider):
    walks = 0
    offscreen_ok = False

    def capture_tree(self, window_id, **kw):
        self.walks += 1
        cap = super().capture_tree(window_id, **kw)
        if self.offscreen_ok:
            for e in cap.elements:
                if e.runtime_id == (5,):
                    e.offscreen = True
        return cap


class ScopedLookalikeProvider(ScopedReads, SameNameGroupsProvider):
    walks = 0

    def capture_tree(self, window_id, **kw):
        self.walks += 1
        return super().capture_tree(window_id, **kw)


class ScopedChildrenTests(unittest.TestCase):
    def setUp(self):
        self.provider = ScopedProvider()
        self.window = Desktop(self.provider).connect("Excel")
        snap = self.window.observe()
        self.group_b = next(e["ref"] for e in snap["elements"] if e["name"] == "B")
        self.root = next(e["ref"] for e in snap["elements"] if e["role"] == "window")
        self.provider.walks = 0

    def test_find_reads_children_without_a_walk(self):
        handle = self.window.find(role="button", name="OK", parent_ref=self.group_b)
        self.assertEqual(handle.element.runtime_id, (5,))
        self.assertEqual(handle.element.parent_ref, self.group_b)
        self.assertEqual(self.provider.walks, 0)
        handle.click()
        self.assertEqual(self.provider.clicked, [5])

    def test_wait_and_batch_read_children_without_a_walk(self):
        handle = self.window.wait_for_element(
            role="button", name="OK", parent_ref=self.group_b, timeout=1
        )
        self.assertEqual(handle.element.runtime_id, (5,))
        result = self.window.batch(
            [
                {
                    "action": "click_element",
                    "locator": {"role": "button", "name": "OK"},
                    "parent_ref": self.group_b,
                }
            ],
            focus_policy="ignore",
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.provider.clicked, [5])
        self.assertEqual(self.provider.walks, 0)

    def test_more_children_than_the_budget_falls_back_to_a_walk(self):
        self.window.find_all(role="group", parent_ref=self.root, max_elements=1)
        self.assertEqual(self.provider.walks, 1)

    def test_offscreen_children_follow_include_offscreen(self):
        self.provider.offscreen_ok = True
        self.assertEqual(self.window.find_all(role="button", parent_ref=self.group_b), [])
        found = self.window.find_all(role="button", parent_ref=self.group_b, include_offscreen=True)
        self.assertEqual([h.element.runtime_id for h in found], [(5,)])

    def test_lookalike_parent_is_not_used(self):
        provider = ScopedLookalikeProvider()
        window = Desktop(provider).connect("Excel")
        first = next(e["ref"] for e in window.observe()["elements"] if e["name"] == "G")
        provider.drop_first = True
        with self.assertRaises(StaleRefError):
            window.find(role="button", name="OK", parent_ref=first)
        self.assertEqual(provider.calls.count(("get_children", ("group", "G", ""))), 0)


class OutcomeUnknownCodeTests(unittest.TestCase):
    def test_error_code_and_hint(self):
        exc = OutcomeUnknownError("Invoke raised")
        self.assertIsInstance(exc, ProviderError)
        self.assertEqual(error_code(exc), "outcome_unknown")
        self.assertIn("observe", describe(exc))


def _import_windows_provider():
    """Import the Windows provider module anywhere, stubbing the Win32 DLLs off Windows.

    Returns ``providers.windows.provider``, which holds ``WindowsProvider`` and the
    UIA names it uses (``UIA_INVOKE``, ``_walk``, ...).
    """
    name = "python_computer_use.providers.windows.provider"
    if sys.platform == "win32":
        return importlib.import_module(name)
    import ctypes.wintypes  # noqa: F401

    dll = mock.MagicMock()
    dll.SetProcessDpiAwarenessContext.return_value = 1
    dll.GetAwarenessFromDpiAwarenessContext.return_value = 2
    names = ("WinDLL", "windll", "WINFUNCTYPE")
    saved = {n: getattr(ctypes, n, None) for n in names}
    ctypes.WinDLL = mock.MagicMock(return_value=dll)
    ctypes.windll = mock.MagicMock()
    ctypes.WINFUNCTYPE = ctypes.CFUNCTYPE
    try:
        return importlib.import_module(name)
    finally:
        for n, v in saved.items():
            if v is None:
                delattr(ctypes, n)
            else:
                setattr(ctypes, n, v)


class _Pattern:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail

    def _act(self):
        self.calls += 1
        if self.fail:
            raise OSError("COM error after the action ran")

    Invoke = Toggle = Select = _act


class _Raw:
    def __init__(self, pat):
        self.pat = pat

    def QueryInterface(self, _iface):
        return self.pat


class _PatternNode:
    def __init__(self, pats):
        self.pats = pats

    def GetCurrentPattern(self, pid):
        if isinstance(self.pats.get(pid), Exception):
            raise self.pats[pid]
        return _Raw(self.pats[pid]) if pid in self.pats else None


class ClickElementIdempotencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = _import_windows_provider()

    def _provider(self, node):
        prov = self.w.WindowsProvider.__new__(self.w.WindowsProvider)
        prov._get_uia = lambda: mock.MagicMock()
        prov._root_element = lambda _wid: None
        prov._locate = lambda _root, _el, for_action=False: node
        prov.click = mock.MagicMock()
        return prov

    def test_failing_invoke_is_not_retried_or_degraded(self):
        invoke, toggle = _Pattern(fail=True), _Pattern()
        node = _PatternNode({self.w.UIA_INVOKE: invoke, self.w.UIA_TOGGLE: toggle})
        prov = self._provider(node)
        with self.assertRaises(OutcomeUnknownError):
            prov.click_element(_el("button", "Delete", 1, 0))
        self.assertEqual((invoke.calls, toggle.calls), (1, 0))
        prov.click.assert_not_called()

    def test_failing_toggle_does_not_fall_back_to_click(self):
        toggle = _Pattern(fail=True)
        prov = self._provider(_PatternNode({self.w.UIA_TOGGLE: toggle}))
        with self.assertRaises(OutcomeUnknownError):
            prov.click_element(_el("checkbox", "Grid", 1, 0))
        self.assertEqual(toggle.calls, 1)
        prov.click.assert_not_called()

    def test_probe_failure_moves_on_to_next_pattern(self):
        toggle = _Pattern()
        node = _PatternNode({self.w.UIA_INVOKE: OSError("no pattern"), self.w.UIA_TOGGLE: toggle})
        prov = self._provider(node)
        prov.click_element(_el("checkbox", "Grid", 1, 0))
        self.assertEqual(toggle.calls, 1)
        prov.click.assert_not_called()


class _Node:
    """UIA node stub: children are linked through the fake walker."""

    CurrentIsOffscreen = False

    def __init__(self, name, offscreen=False):
        self.name = name
        self.CurrentIsOffscreen = offscreen
        self.children: list[_Node] = []
        self.CurrentBoundingRectangle = mock.Mock(left=0, top=0, right=10, bottom=10)


class _Walker:
    def __init__(self):
        self.next_calls = 0

    def GetFirstChildElement(self, node):
        return node.children[0] if node.children else None

    def GetNextSiblingElement(self, node):
        self.next_calls += 1
        siblings = node.parent.children
        i = siblings.index(node) + 1
        return siblings[i] if i < len(siblings) else None


class WalkBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = _import_windows_provider()

    def _tree(self, n, offscreen_first=0):
        root = _Node("root")
        for i in range(n):
            c = _Node(f"c{i}", offscreen=i < offscreen_first)
            c.parent = root
            root.children.append(c)
        return root

    def _walk(self, root, max_elements, include_offscreen=True):
        walker = _Walker()
        uia = mock.Mock(walker=walker)
        truncated = [False]
        seen = [
            n.name
            for n, _p in self.w._walk(
                uia, root, 8, max_elements, include_offscreen, truncated, cached=False
            )
        ]
        return seen, truncated[0], walker.next_calls

    def test_siblings_are_not_collected_past_the_budget(self):
        seen, truncated, next_calls = self._walk(self._tree(20000), 50)
        self.assertEqual(len(seen), 50)
        self.assertTrue(truncated)
        self.assertLess(next_calls, 100)

    def test_exact_fit_is_not_truncated(self):
        seen, truncated, _ = self._walk(self._tree(9), 10)
        self.assertEqual(len(seen), 10)
        self.assertFalse(truncated)

    def test_depth_first_order_is_kept_under_a_budget(self):
        # Pending siblings of an ancestor must not starve its descendants.
        root = self._tree(10)
        grandchild = _Node("g0")
        grandchild.parent = root.children[0]
        root.children[0].children.append(grandchild)
        seen, truncated, _ = self._walk(root, 5)
        self.assertEqual(seen, ["root", "c0", "g0", "c1", "c2"])
        self.assertTrue(truncated)

    def test_offscreen_siblings_do_not_use_up_the_budget(self):
        seen, truncated, _ = self._walk(
            self._tree(300, offscreen_first=200), 50, include_offscreen=False
        )
        self.assertEqual(seen[0], "root")
        self.assertEqual(seen[1], "c200")
        self.assertEqual(len(seen), 50)
        self.assertTrue(truncated)


if __name__ == "__main__":
    unittest.main()
