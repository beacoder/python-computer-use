"""Regression tests: duplicate controls, deep refs, failed batch verifies, batch images, keys."""

from __future__ import annotations

import asyncio
import json
import unittest

from python_computer_use.core.desktop import DEEP_MAX_DEPTH, DEEP_MAX_ELEMENTS, Desktop
from python_computer_use.core.keys import EXTENDED_VKS, VK, parse_chord, utf16_units
from python_computer_use.core.state import StateManager
from python_computer_use.core.types import Element, Rect
from python_computer_use.mcp import server as mcp_server
from python_computer_use.providers.base import AmbiguousElementError, StaleRefError, WaitTimeout
from tests.test_core import FakeProvider


def _el(role, name, aid, rid=(), wid="w1", value_pattern=False):
    return Element(
        "",
        role,
        name,
        aid,
        True,
        Rect(0, 0, 10, 10),
        None,
        wid,
        (role, name, aid),
        runtime_id=rid,
        patterns=("value",) if value_pattern else (),
    )


class DeepProvider(FakeProvider):
    """w1 holds two identical "Delete" buttons and a field only a deep walk reaches."""

    def __init__(self) -> None:
        super().__init__()
        self.tree["w1"] = [
            _el("window", "Notepad", "", (0,)),
            _el("button", "Delete", "", (1,)),
            _el("button", "Delete", "", (2,)),
            _el("edit", "Deep", "deep", (9,), value_pattern=True),
        ]
        self.deep_present = True

    def capture_tree(self, window_id, **kw):
        cap = super().capture_tree(window_id, **kw)
        for copy, orig in zip(cap.elements, self.tree[window_id], strict=False):
            copy.runtime_id = orig.runtime_id
        if window_id == "w1":
            deep = kw.get("max_depth", 8) >= DEEP_MAX_DEPTH
            cap.truncated = not deep
            cap.elements = [
                e for e in cap.elements if e.name != "Deep" or (deep and self.deep_present)
            ]
        return cap

    def click_element(self, element):
        self.calls.append(("click_element", element.runtime_id))


class ResolveTests(unittest.TestCase):
    def _state_with(self, *elements):
        state = StateManager()
        state.new_snapshot("w1", list(elements))
        return state

    def test_runtime_id_picks_the_right_duplicate(self):
        a, b = _el("button", "OK", "", (1,)), _el("button", "OK", "", (2,))
        state = self._state_with(a, b)
        fresh = [_el("button", "OK", "", (1,)), _el("button", "OK", "", (2,))]
        self.assertEqual(state.resolve(b.ref, "w1", lambda: fresh).runtime_id, (2,))

    def test_duplicates_without_runtime_match_are_ambiguous(self):
        a = _el("button", "OK", "", (1,))
        state = self._state_with(a)
        fresh = [_el("button", "OK", "", (7,)), _el("button", "OK", "", (8,))]
        with self.assertRaises(AmbiguousElementError):
            state.resolve(a.ref, "w1", lambda: fresh)

    def test_single_match_survives_runtime_id_change(self):
        a = _el("button", "OK", "", (1,))
        state = self._state_with(a)
        resolved = state.resolve(a.ref, "w1", lambda: [_el("button", "OK", "", (5,))])
        self.assertEqual(resolved.ref, a.ref)

    def test_vanished_duplicate_does_not_resolve_to_its_twin(self):
        a, b = _el("button", "OK", "", (1,)), _el("button", "OK", "", (2,))
        state = self._state_with(a, b)
        with self.assertRaises(StaleRefError):
            state.resolve(a.ref, "w1", lambda: [_el("button", "OK", "", (2,))])


class DeepRefTests(unittest.TestCase):
    def setUp(self):
        self.provider = DeepProvider()
        self.desktop = Desktop(self.provider)
        self.window = self.desktop.connect("Notepad")

    def _deep(self):
        return self.window.find(
            automation_id="deep", max_depth=DEEP_MAX_DEPTH, max_elements=DEEP_MAX_ELEMENTS
        )

    def test_click_reaches_second_duplicate(self):
        second = self.window.find_all(role="button")[1]
        second.click()
        self.assertIn(("click_element", (2,)), self.provider.calls)

    def test_deep_ref_works_outside_batch(self):
        handle = self._deep()
        handle.set_value("hello")
        self.assertEqual(handle.get_value(), "hello")
        self.assertTrue(self.window.verify_visible(handle))
        self.assertTrue(self.window.verify_value(handle, "hello"))
        self.assertTrue(self.window.wait_for_enabled(handle, timeout=0))

    def test_untruncated_miss_does_not_walk_deep(self):
        el = self.window.find_all(role="button")[0]
        self.provider.tree["w1"] = self.provider.tree["w1"][:1]  # buttons gone
        self.provider.capture_kwargs.clear()
        orig = self.provider.capture_tree

        def untruncated(window_id, **kw):
            cap = orig(window_id, **kw)
            cap.truncated = False
            return cap

        self.provider.capture_tree = untruncated  # type: ignore[method-assign]
        with self.assertRaises(StaleRefError):
            el.click()
        self.assertEqual(len(self.provider.capture_kwargs), 1)

    def test_wait_for_hidden_tracks_the_ref(self):
        handle = self._deep()
        self.assertFalse(self.window.wait_for_hidden(handle, timeout=0))
        self.provider.deep_present = False
        self.assertTrue(self.window.wait_for_hidden(handle, timeout=0))

    def test_wait_for_hidden_ignores_identical_sibling(self):
        first = self.window.find_all(role="button")[0]
        self.provider.tree["w1"] = [e for e in self.provider.tree["w1"] if e.runtime_id != (1,)]
        self.assertTrue(self.window.wait_for_hidden(first, timeout=0))

    def test_wait_for_element_budget(self):
        with self.assertRaises(WaitTimeout):
            self.window.wait_for_element(automation_id="deep", timeout=0)
        handle = self.window.wait_for_element(
            automation_id="deep", timeout=0, max_depth=DEEP_MAX_DEPTH
        )
        self.assertEqual(handle.element.name, "Deep")

    def test_batch_failed_verify_step_stops(self):
        handle = self._deep()
        result = self.window.batch(
            [
                {"action": "verify_value", "ref": handle.element.ref, "expected": "nope"},
                {"action": "get_value", "ref": handle.element.ref},
            ]
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"][0]["status"], "verification_failed")
        self.assertEqual(len(result["results"]), 1)

    def test_batch_wait_for_element_is_deep(self):
        result = self.window.batch([{"action": "wait_for_element", "automation_id": "deep"}])
        self.assertEqual(result["status"], "success", result)


class McpTests(unittest.TestCase):
    def setUp(self):
        self._saved = mcp_server._desktop
        mcp_server._desktop = Desktop(DeepProvider())
        self.srv = mcp_server.build_server()

    def tearDown(self):
        mcp_server._desktop = self._saved

    def _call(self, name, **args):
        result = asyncio.run(self.srv.call_tool(name, args))
        return getattr(result, "content", result)

    def test_wait_element_defaults_to_find_budget(self):
        content = self._call("wait", condition="element", window_id="w1", automation_id="deep")
        self.assertEqual(json.loads(content[0].text)["name"], "Deep")

    def test_batch_screenshot_returns_image_block(self):
        steps = [{"action": "screenshot"}, {"action": "screenshot", "max_width": 0}]
        content = self._call("batch", window_id="w1", steps=steps)
        payload = json.loads(content[0].text)
        self.assertEqual([c.type for c in content], ["text", "image", "image"])
        self.assertEqual([r["image_index"] for r in payload["results"]], [0, 1])
        self.assertNotIn("image", payload["results"][0])
        self.assertIn("elapsed_ms", payload)
        opts = mcp_server._desktop.provider.screenshot_opts
        self.assertEqual([o["max_width"] for o in opts], [1600, 0])


class TypeReadbackTests(unittest.TestCase):
    def _readback(self, before, typed, received):
        provider = FakeProvider()
        provider.focused = {"role": "edit", "name": "Body", "automation_id": "b", "value": before}
        provider.type_mangle = received
        return Desktop(provider).type_text_with_readback(typed)

    def test_existing_text_does_not_count_as_typed(self):
        for before, typed, received in (("hello", "hello", "hel"), ("Dear team,", "team", "t")):
            with self.subTest(before=before):
                self.assertFalse(self._readback(before, typed, received)["passed"])

    def test_complete_input_passes_even_if_repeated(self):
        self.assertTrue(self._readback("aa", "a", "a")["passed"])
        self.assertTrue(self._readback("x", "line1\nline2", "line1\nline2")["passed"])


class KeyTests(unittest.TestCase):
    def test_parse_chord(self):
        cases = {
            "ctrl+s": ["ctrl", "s"],
            "Ctrl+Shift+S": ["ctrl", "shift", "s"],
            "ctrl++": ["ctrl", "+"],
            "+": ["+"],
            "ctrl + a": ["ctrl", "a"],
            "backspace": ["backspace"],
        }
        for key, parts in cases.items():
            self.assertEqual(parse_chord(key), parts, key)
        for bad in ("", "ctrl+", "+a+", "ctrl++a"):
            with self.assertRaises(ValueError, msg=bad):
                parse_chord(bad)

    def test_key_names(self):
        for name in ("backspace", "capslock", "win", "num5", "f24", "+", "minus", "pgdn"):
            self.assertIn(name, VK)
        self.assertEqual(VK["f1"], 0x70)
        self.assertEqual(VK["f12"], 0x7B)
        self.assertIn(VK["left"], EXTENDED_VKS)
        self.assertNotIn(VK["num4"], EXTENDED_VKS)

    def test_utf16_units(self):
        self.assertEqual(utf16_units("a"), [0x61])
        self.assertEqual(utf16_units("😀"), [0xD83D, 0xDE00])


if __name__ == "__main__":
    unittest.main()
