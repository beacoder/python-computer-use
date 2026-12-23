"""Regression tests: duplicate controls, deep refs, failed batch verifies, batch images, keys."""

from __future__ import annotations

import asyncio
import json
import math
import time
import unittest

from python_computer_use.core.desktop import DEEP_MAX_DEPTH, DEEP_MAX_ELEMENTS, Desktop
from python_computer_use.core.keys import EXTENDED_VKS, VK, parse_chord, utf16_units
from python_computer_use.core.state import StateManager
from python_computer_use.core.types import Element, Rect
from python_computer_use.mcp import server as mcp_server
from python_computer_use.providers.base import (
    AmbiguousElementError,
    ElementNotFoundError,
    SearchCapError,
    StaleRefError,
    WaitTimeout,
)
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
        self.assertEqual(result["results"][1]["status"], "skipped")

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
        self.assertEqual(payload["results"][0]["image"]["width"], 800)
        self.assertNotIn("rect", payload["results"][0])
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

    def test_replaced_selection_sharing_a_prefix_passes(self):
        provider = FakeProvider()
        provider.focused = {"role": "edit", "name": "F", "automation_id": "f", "value": "cu-a.txt"}
        desktop = Desktop(provider)
        original = provider.type_text

        def replace_selection(text):
            original(text)
            provider.focused = {**provider.focused, "value": text}
            return text

        provider.type_text = replace_selection  # type: ignore[method-assign]
        self.assertTrue(desktop.type_text_with_readback("cu-dialog")["passed"])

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
        for name in ("backspace", "capslock", "win", "num5", "f24", "plus", "minus", "pgdn"):
            self.assertIn(name, VK)
        # Single characters are resolved through the keyboard layout instead.
        for char in ("+", "-", ",", ".", ";"):
            self.assertNotIn(char, VK)
        self.assertEqual(VK["f1"], 0x70)
        self.assertEqual(VK["f12"], 0x7B)
        self.assertIn(VK["left"], EXTENDED_VKS)
        self.assertNotIn(VK["num4"], EXTENDED_VKS)

    def test_utf16_units(self):
        self.assertEqual(utf16_units("a"), [0x61])
        self.assertEqual(utf16_units("😀"), [0xD83D, 0xDE00])


if __name__ == "__main__":
    unittest.main()


class BatchImprovementTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.provider.w2_active = True
        self.provider.focused = {"role": "edit", "name": "File", "automation_id": "fn", "value": ""}
        self.desktop = Desktop(self.provider)
        self.excel = self.desktop.connect("Excel")

    def _add_dialog(self, owner):
        from python_computer_use.core.types import WindowInfo

        self.provider.windows["w3"] = WindowInfo(
            "w3", "Save As", "excel.exe", Rect(200, 200, 400, 300), True, True
        )
        self.provider.w2_active = False
        w1 = self.provider.windows["w1"]
        self.provider.windows["w1"] = WindowInfo(*[*vars(w1).values()][:4], False, True)
        self.provider.owner_window_id = lambda wid: owner if wid == "w3" else None  # type: ignore[method-assign]

    def test_type_text_step_reads_back(self):
        self.provider.type_mangle = "rep"
        result = self.excel.batch(
            [{"action": "type_text", "text": "report"}, {"action": "keypress", "key": "enter"}]
        )
        self.assertEqual(result["results"][0]["status"], "verification_failed")
        self.assertEqual(result["results"][1]["status"], "skipped")
        self.assertNotIn(("press_key", "enter"), self.provider.calls)

    def test_input_step_reports_focused_control(self):
        result = self.excel.batch([{"action": "keypress", "key": "enter"}])
        self.assertEqual(result["results"][0]["delivered_to"]["focused"]["name"], "File")

    def test_unknown_step_key_is_rejected_with_hint(self):
        result = self.excel.batch([{"action": "wait_for_stable", "timout": 1}])
        self.assertEqual(result["completed_steps"], 0)
        self.assertIn("did you mean 'timeout'", result["validation_errors"][0])

    def test_expected_only_allowed_with_verify(self):
        steps = [{"action": "click_element", "locator": {"name": "Save"}, "expected": "x"}]
        self.assertTrue(self.excel.batch(steps)["validation_errors"])

    def test_owned_dialog_receives_input(self):
        self._add_dialog(owner="w2")
        result = self.excel.batch([{"action": "type_text", "text": "a"}])
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["results"][0]["delivered_to"]["window_id"], "w3")
        self.assertEqual(self.provider.activate_calls, 0)

    def test_unowned_foreground_window_is_refused(self):
        self._add_dialog(owner=None)
        result = self.excel.batch([{"action": "type_text", "text": "a"}])
        self.assertEqual(result["status"], "failed")
        self.assertNotIn(("type_text", "a"), self.provider.calls)

    def test_owner_cycle_terminates(self):
        self.provider.owner_window_id = lambda wid: "w9" if wid == "w8" else "w8"  # type: ignore[method-assign]
        self.assertFalse(self.desktop.receives_input_for("w2", "w8"))

    def test_act_accepts_owned_dialog(self):
        self._add_dialog(owner="w2")
        saved = mcp_server._desktop
        mcp_server._desktop = self.desktop
        try:
            srv = mcp_server.build_server()
            result = asyncio.run(
                srv.call_tool("act", {"action": "keypress", "key": "enter", "window_id": "w2"})
            )
        finally:
            mcp_server._desktop = saved
        payload = json.loads(getattr(result, "content", result)[0].text)
        self.assertTrue(payload["ok"], payload)

    def test_locator_for_new_ui_rewalks_at_normal_budget(self):
        original = self.provider.click_element

        def click(el):
            original(el)
            self.provider.show_late_btn = True

        self.provider.click_element = click  # type: ignore[method-assign]
        result = self.excel.batch(
            [
                {"action": "click_element", "locator": {"name": "Save"}},
                {"action": "click_element", "locator": {"automation_id": "lateBtn"}},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        budgets = {k.get("max_elements") for k in self.provider.capture_kwargs}
        self.assertEqual(budgets, {500})

    def test_locator_escalates_when_walk_truncated(self):
        provider = DeepProvider()
        window = Desktop(provider).connect("Notepad")
        result = window.batch(
            [{"action": "get_value", "locator": {"automation_id": "deep"}}], verify_focus=False
        )
        self.assertEqual(result["status"], "success", result)
        self.assertIn(DEEP_MAX_ELEMENTS, [k.get("max_elements") for k in provider.capture_kwargs])


class FastProvider(FakeProvider):
    """FakeProvider with read_element/find_elements; counts full tree walks."""

    def __init__(self) -> None:
        super().__init__()
        self.walks = 0
        self.reads = 0
        self.list_calls = 0
        self.cap_hit = False

    def capture_tree(self, window_id, **kw):
        self.walks += 1
        return super().capture_tree(window_id, **kw)

    def list_windows(self):
        self.list_calls += 1
        return super().list_windows()

    def _live(self, window_id):
        # FakeProvider.capture_tree directly: not counted as a core-requested walk.
        return super().capture_tree(window_id).elements

    def read_element(self, element):
        self.reads += 1
        if self.cap_hit:
            raise SearchCapError("cap")
        matches = [e for e in self._live(element.window_id) if e.identity == element.identity]
        if not matches:
            raise ElementNotFoundError("gone")
        if len(matches) > 1:
            raise AmbiguousElementError("ambiguous")
        live = matches[0]
        live.states = self.chk_states or live.states if live.role == "checkbox" else live.states
        return live

    def find_elements(self, window_id, *, role=None, name=None, automation_id=None, **_kw):
        return [
            e
            for e in self._live(window_id)
            if (role is None or e.role == role)
            and (name is None or e.name == name)
            and (automation_id is None or e.automation_id == automation_id)
        ]


class FastPathTests(unittest.TestCase):
    def setUp(self):
        self.provider = FastProvider()
        self.provider.w2_active = True
        self.provider.mutate_states = True
        self.desktop = Desktop(self.provider)
        self.excel = self.desktop.connect("Excel")

    def test_actions_verify_and_waits_do_no_tree_walks(self):
        title = self.excel.find(automation_id="edtTitle")
        chk = self.excel.find(role="checkbox")
        self.provider.walks = 0
        self.assertTrue(self.excel.verified_element_action("set_value", title, value="v")["ok"])
        self.assertTrue(self.excel.verified_element_action("toggle", chk)["ok"])
        self.assertTrue(self.excel.verify_value(title, "v"))
        self.assertTrue(self.excel.wait_for_state(chk, "checked", timeout=0))
        self.assertTrue(self.excel.wait_for_enabled(chk, timeout=0))
        self.excel.wait_for_element(automation_id="edtTitle", timeout=0)
        self.assertEqual(self.provider.walks, 0)

    def test_batch_locators_do_no_tree_walks(self):
        self.provider.walks = 0
        result = self.excel.batch(
            [
                {"action": "set_value", "locator": {"automation_id": "edtTitle"}, "value": "a"},
                {
                    "action": "verify_value",
                    "locator": {"automation_id": "edtTitle"},
                    "expected": "a",
                },
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.provider.walks, 0)

    def test_gone_element_is_stale(self):
        save = self.excel.find(name="Save")
        self.provider.tree["w2"] = [e for e in self.provider.tree["w2"] if e.name != "Save"]
        with self.assertRaises(StaleRefError):
            save.click()
        self.assertTrue(self.excel.wait_for_hidden(save, timeout=0))

    def test_search_cap_is_not_reported_as_hidden(self):
        save = self.excel.find(name="Save")
        self.provider.cap_hit = True
        self.assertFalse(self.excel.wait_for_hidden(save, timeout=0))

    def test_parent_ref_filter_still_walks(self):
        root = self.excel.find(role="window")
        self.provider.walks = 0
        self.excel.find_all(parent_ref=root.element.ref)
        self.assertEqual(self.provider.walks, 1)

    def test_providers_without_fast_paths_still_work(self):
        plain = Desktop(FakeProvider()).connect("Excel")
        handle = plain.find(automation_id="edtTitle")
        handle.set_value("x")
        self.assertEqual(handle.get_value(), "x")
        self.assertIs(plain._desktop._fast["read"], False)
        self.assertIn(("get_value", ("edit", "Title", "edtTitle")), plain._provider.calls)

    def _get_values(self):
        return [c for c in self.provider.calls if c[0] == "get_value"]

    def test_element_actions_read_the_target_once_before_and_once_after(self):
        title = self.excel.find(automation_id="edtTitle")
        self.provider.reads = 0
        result = self.excel.verified_element_action("set_value", title, value="v")
        self.assertTrue(result["verification"]["passed"], result)
        self.assertEqual(self.provider.reads, 2)  # before + after; readback uses the after read
        self.assertEqual(self._get_values(), [])

    def test_value_reads_use_the_live_read(self):
        title = self.excel.find(automation_id="edtTitle")
        title.set_value("v")
        self.provider.reads = 0
        self.assertEqual(title.get_value(), "v")
        self.assertTrue(self.excel.verify_value(title, "v"))
        self.assertTrue(self.excel.wait_for_value(title, "v", timeout=0))
        self.assertTrue(self.excel.check(title, "value", "v")["verified"])
        self.assertEqual(self.provider.reads, 4)
        self.assertEqual(self._get_values(), [])

    def test_batch_element_steps_reuse_the_resolved_target(self):
        cases = {
            "plain": ({}, 1),
            "auto_verify": ({"auto_verify": True}, 2),
            "no capture_reuse": ({"capture_reuse": False}, 1),
        }
        for name, (options, reads) in cases.items():
            with self.subTest(name):
                self.provider.reads = 0
                result = self.excel.batch(
                    [
                        {
                            "action": "set_value",
                            "locator": {"automation_id": "edtTitle"},
                            "value": "a",
                        }
                    ],
                    **options,
                )
                self.assertEqual(result["status"], "success", result)
                self.assertEqual(self.provider.reads, reads)
        self.assertEqual(self._get_values(), [])

    def test_verify_none_keeps_auto_verify(self):
        self.provider.reads = 0
        result = self.excel.batch(
            [
                {
                    "action": "set_value",
                    "locator": {"automation_id": "edtTitle"},
                    "value": "a",
                    "verify": None,
                }
            ],
            auto_verify=True,
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.provider.reads, 2)  # before + after: auto_verify still ran
        self.assertTrue(result["results"][0]["verification"]["performed"], result)
        self.assertEqual(self._get_values(), [])

    def test_scrolled_target_is_read_again_before_acting(self):
        self.provider.show_offscreen = True
        for e in self.provider.tree["w2"]:
            if e.automation_id == "edtTitle":
                e.offscreen = True
        self.provider.reads = 0
        result = self.excel.batch(
            [{"action": "set_value", "locator": {"automation_id": "edtTitle"}, "value": "a"}]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertTrue(result["results"][0].get("auto_scrolled"), result)
        self.assertEqual(self.provider.reads, 2)  # before the scroll, then the new position

    def test_passing_focus_checks_skip_the_focused_control_read(self):
        title = self.excel.find(automation_id="edtTitle")
        result = self.excel.verified_element_action("click_element", title)
        self.assertTrue(result["verification"]["passed"], result)
        self.provider.focused_reads = 0
        self.assertEqual(self.excel.check(title, "focus"), {"verified": True})
        self.assertEqual(self.provider.focused_reads, 0)
        self.provider.focus_contains_false = True
        self.assertFalse(self.excel.check(title, "focus")["verified"])
        self.assertEqual(self.provider.focused_reads, 1)


class McpPayloadTests(unittest.TestCase):
    def setUp(self):
        self._saved = mcp_server._desktop
        self.provider = FastProvider()
        mcp_server._desktop = Desktop(self.provider)
        self.srv = mcp_server.build_server()

    def tearDown(self):
        mcp_server._desktop = self._saved

    def _text(self, name, **args):
        result = asyncio.run(self.srv.call_tool(name, args))
        return getattr(result, "content", result)[0].text

    def test_payload_is_compact_and_drops_empty_fields(self):
        text = self._text("observe", window_id="w2")
        self.assertNotIn("\n", text)
        elements = json.loads(text)["elements"]
        save = next(e for e in elements if e["name"] == "Save")
        self.assertEqual(save["automation_id"], "FileSave")
        for key in ("help_text", "value", "states", "offscreen"):
            self.assertNotIn(key, save)
        self.assertIn("enabled", save)
        chk = next(e for e in elements if e["role"] == "checkbox")
        self.assertEqual(chk["states"], ["unchecked"])

    def test_window_tools_do_not_enumerate_windows(self):
        self.provider.list_calls = 0
        self._text("observe", window_id="w2", mode="find", role="button")
        self._text("wait", condition="active", window_id="w2", timeout=0)
        self.assertEqual(self.provider.list_calls, 0)

    def test_unknown_window_still_errors(self):
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.srv.call_tool("observe", {"window_id": "nope"}))
        self.assertIn("Unknown window_id", str(ctx.exception))


class ReviewFixTests(unittest.TestCase):
    def setUp(self):
        self.provider = FastProvider()
        self.provider.w2_active = True
        self.desktop = Desktop(self.provider)
        self.excel = self.desktop.connect("Excel")

    def test_verify_option_on_input_step_is_rejected(self):
        result = self.excel.batch([{"action": "keypress", "key": "enter", "verify": "visible"}])
        self.assertIn("'verify' is not supported", result["validation_errors"][0])
        self.assertNotIn(("press_key", "enter"), self.provider.calls)

    def test_long_locator_batch_keeps_earlier_refs(self):
        old = self.excel.find(name="Save").element.ref
        step = {"action": "get_value", "locator": {"automation_id": "edtTitle"}}
        self.assertEqual(self.excel.batch([step] * 40)["status"], "success")
        self.desktop.state.get_element(old)  # not evicted

    def test_repeated_registration_is_not_a_duplicate(self):
        state = StateManager()
        snap = state.new_snapshot("w1", [_el("button", "OK", "", (1,))])
        state.extend_snapshot(snap.snapshot_id, [_el("button", "OK", "", (1,))])
        ref = snap.elements[0].ref
        # Same control re-rendered with a new RuntimeId: still resolvable.
        resolved = state.resolve(ref, "w1", lambda: [_el("button", "OK", "", (9,))])
        self.assertEqual(resolved.ref, ref)


class BatchContractTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.desktop = Desktop(self.provider)
        self.excel = self.desktop.connect("Excel")

    def test_bad_value_types_fail_before_any_step_runs(self):
        result = self.excel.batch(
            [
                {"action": "hotkey", "keys": ["ctrl", "s"]},
                {"action": "click", "x": "abc", "y": 100},
                {"action": "hotkey", "keys": "ctrl+s"},
                {"action": "wait_for_stable", "interval": 0},
                {"action": "observe", "max_depth": 2.5},
            ],
            focus_policy="ignore",
        )
        errors = result["validation_errors"]
        self.assertEqual(result["completed_steps"], 0)
        self.assertEqual(len(errors), 4, errors)
        self.assertIn("x must be an integer", errors[0])
        self.assertIn("keys must be a non-empty list", errors[1])
        self.assertFalse([c for c in self.provider.calls if c[0] == "hotkey"])

    def test_values_the_executor_accepts_still_validate(self):
        steps = [
            {"action": "screenshot", "image_format": "jpg"},
            {"action": "screenshot", "image_format": "JPEG"},
            {"action": "click_element", "ref": None, "locator": {"role": "button", "name": None}},
        ]
        self.assertEqual(self.excel._validate_batch_steps(steps), [])

    def test_empty_ref_is_always_rejected(self):
        cases = [
            ({"action": "click_element", "ref": ""}, "'ref' must be a non-empty string"),
            (
                {"action": "get_value", "ref": "", "locator": {"name": "Title"}},
                "'ref' must be a non-empty string",
            ),
            ({"action": "click_element", "ref": None}, "requires 'ref' or 'locator'"),
        ]
        for step, needle in cases:
            with self.subTest(step=step):
                errors = self.excel._validate_batch_steps([step])
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(needle, errors[0])
        # None means "not given", so with a locator it stays legal.
        self.assertEqual(
            self.excel._validate_batch_steps(
                [{"action": "get_value", "ref": None, "locator": {"name": "Title"}}]
            ),
            [],
        )

    def test_empty_parent_ref_is_rejected(self):
        step = {"action": "get_value", "ref": "e1", "parent_ref": ""}
        errors = self.excel._validate_batch_steps([step])
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("'parent_ref' must be a non-empty string", errors[0])
        # None means "not given".
        self.assertEqual(
            self.excel._validate_batch_steps(
                [{"action": "get_value", "ref": "e1", "parent_ref": None}]
            ),
            [],
        )

    def test_bool_options_must_be_bools(self):
        for option in ("auto_verify", "verify_focus", "capture_reuse"):
            with self.subTest(option=option), self.assertRaises(ValueError) as raised:
                self.excel.batch([], **{option: "false"})  # type: ignore[arg-type]
            self.assertIn(f"{option} must be true or false", str(raised.exception))

    def test_duplicate_capture_name_is_rejected(self):
        step = {"action": "click_element", "locator": {"name": "Save"}, "as": "btn"}
        errors = self.excel._validate_batch_steps([step, dict(step)])
        self.assertEqual(len(errors), 1)
        self.assertIn("already used", errors[0])

    def test_capture_must_be_declared_by_an_earlier_step(self):
        hotkey = {"action": "hotkey", "keys": ["ctrl", "s"]}
        wait = {"action": "wait_for_element", "role": "dialog", "as": "dlg"}
        cases = {
            "undeclared": [hotkey, {"action": "click_element", "ref": "$save"}],
            "forward": [hotkey, {"action": "click_element", "ref": "$dlg"}, wait],
            "self": [{"action": "click_element", "ref": "$btn", "as": "btn"}],
            "parent_ref": [
                hotkey,
                {"action": "click_element", "locator": {"name": "OK"}, "parent_ref": "$dlg"},
                wait,
            ],
        }
        for name, steps in cases.items():
            with self.subTest(name):
                result = self.excel.batch(steps, focus_policy="ignore")
                self.assertEqual(len(result["validation_errors"]), 1, result)
                self.assertIn("refers to no earlier step's 'as'", result["validation_errors"][0])
                self.assertFalse([c for c in self.provider.calls if c[0] == "hotkey"])
        declared = [
            wait,
            {"action": "click_element", "locator": {"name": "OK"}, "parent_ref": "$dlg"},
        ]
        self.assertEqual(self.excel._validate_batch_steps(declared), [])

    def test_ref_excludes_locator_and_parent_ref(self):
        for key, val in (("locator", {"role": "button", "name": "Save"}), ("parent_ref", "e2")):
            with self.subTest(key):
                errors = self.excel._validate_batch_steps(
                    [{"action": "click_element", "ref": "e1", key: val}]
                )
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"either 'ref' or {key!r}", errors[0])

    def test_non_finite_numbers_are_rejected(self):
        for key, action in (("timeout", "wait_for_active"), ("interval", "wait_for_active")):
            for bad in (math.inf, math.nan):
                with self.subTest(key=key, value=bad):
                    errors = self.excel._validate_batch_steps([{"action": action, key: bad}])
                    self.assertEqual(len(errors), 1, errors)
        for option in ("step_timeout", "batch_timeout", "auto_wait"):
            for bad in (math.inf, -math.inf, math.nan):
                with self.subTest(option=option, value=bad), self.assertRaises(ValueError):
                    self.excel.batch([], **{option: bad})
        with self.assertRaises(ValueError):
            self.excel.batch([], on_error=[])  # type: ignore[arg-type]

    def test_unhashable_enum_values_are_validation_errors(self):
        steps = [
            {"action": "click_element", "ref": "e1", "verify": []},
            {"action": "observe", "format": {}},
        ]
        errors = self.excel._validate_batch_steps(steps)
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("verify must be one of", errors[0])
        self.assertIn("format must be one of", errors[1])

    def test_auto_wait_stops_at_the_batch_deadline(self):
        started = time.monotonic()
        result = self.excel.batch(
            [{"action": "click_element", "locator": {"name": "Nope"}}],
            batch_timeout=0.3,
            step_timeout=10,
            auto_wait=5,
        )
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(result["results"][0]["status"], "failed")

    def test_focus_policy_require_does_not_activate(self):
        self.provider.activate_succeeds_after = 1
        result = self.excel.batch([{"action": "keypress", "key": "enter"}], focus_policy="require")
        self.assertEqual(result["results"][0]["status"], "failed")
        self.assertIn("focus_policy='require'", result["results"][0]["error"])
        self.assertEqual(result["results"][0]["error_code"], "not_foreground")
        self.assertNotIn(("activate", "w2"), self.provider.calls)
        self.assertNotIn(("press_key", "enter"), self.provider.calls)

    def test_focus_policy_ignore_skips_the_check(self):
        result = self.excel.batch([{"action": "keypress", "key": "enter"}], focus_policy="ignore")
        self.assertEqual(result["status"], "success")
        self.assertNotIn(("activate", "w2"), self.provider.calls)

    def test_focus_policy_is_validated(self):
        with self.assertRaises(ValueError):
            self.excel.batch([], focus_policy="steal")

    def test_stop_and_batch_timeout_skips_carry_a_reason(self):
        steps = [
            {"action": "verify_visible", "locator": {"name": "Nope"}},
            {"action": "get_value", "locator": {"name": "Nope"}},
        ]
        result = self.excel.batch(steps, auto_wait=0)
        self.assertEqual(result["status"], "failed")
        self.assertEqual([r["status"] for r in result["results"]], ["failed", "skipped"], result)
        self.assertEqual(result["results"][1]["reason"], "previous_step_failed")
        self.assertEqual(result["completed_steps"], 1)
        slow = [{"action": "wait_for_stable", "timeout": 0.2, "settle": 1}, steps[1]]
        result = self.excel.batch(slow, batch_timeout=0.1, on_error="continue")
        self.assertEqual(result["results"][1]["reason"], "batch_timeout")

    def test_batch_errors_name_the_public_method(self):
        with self.assertRaisesRegex(TypeError, r"^Window\.batch\(\) got an unexpected"):
            self.excel.batch([], on_eror="stop")
