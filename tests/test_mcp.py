from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace

from python_computer_use.core.desktop import Desktop
from python_computer_use.core.types import Monitor, Rect, WindowInfo
from python_computer_use.mcp import server as mcp_server
from tests.test_core import FakeProvider


class McpServerTests(unittest.TestCase):
    def setUp(self):
        self._saved = mcp_server._desktop
        mcp_server._desktop = Desktop(FakeProvider())

    def tearDown(self):
        mcp_server._desktop = self._saved

    def _call(self, tool_name: str, **args):
        from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

        srv = mcp_server.build_server()
        tools = {t.name: t for t in asyncio.run(srv.list_tools())}
        self.assertIn(tool_name, tools, f"tool {tool_name} not registered")
        try:
            return asyncio.run(srv.call_tool(tool_name, args))
        except (ToolError, UnexpectedToolError) as exc:
            # Mirrors the real server: _handle_call_tool turns every ToolError
            # (deliberate or crash-wrapped) into an is_error result.
            return SimpleNamespace(is_error=True, content=[SimpleNamespace(text=str(exc))])

    @property
    def desktop(self):
        return mcp_server._desktop

    # ── Tool surface ─────────────────────────────────────────────────

    def test_tool_count(self):
        srv = mcp_server.build_server()
        tools = asyncio.run(srv.list_tools())
        self.assertEqual(len(tools), 8)

    def test_tool_names(self):
        srv = mcp_server.build_server()
        tools = {t.name for t in asyncio.run(srv.list_tools())}
        expected = {
            "list_windows",
            "get_active_window",
            "activate_window",
            "observe",
            "act",
            "batch",
            "wait",
            "verify",
        }
        self.assertEqual(tools, expected)

    def test_instructions_cover_every_tool(self):
        # Usage guidance ("when to use / when NOT to use") lives in the
        # server-level instructions, keyed per tool; each tool's description
        # stays a short factual contract.
        self.assertEqual(
            set(mcp_server._TOOL_INSTRUCTIONS),
            {
                "list_windows",
                "get_active_window",
                "activate_window",
                "observe",
                "act",
                "batch",
                "wait",
                "verify",
            },
        )
        srv = mcp_server.build_server()
        instructions = srv.instructions
        for name in mcp_server._TOOL_INSTRUCTIONS:
            self.assertIn(name, instructions, f"instructions miss {name}")
        for tool in asyncio.run(srv.list_tools()):
            self.assertNotIn("When to use", tool.description, tool.name)
            self.assertNotIn("When NOT to use", tool.description, tool.name)

    def test_discriminators_are_schema_enums(self):
        srv = mcp_server.build_server()
        tools = {t.name: t for t in asyncio.run(srv.list_tools())}
        cases = {
            ("observe", "mode"): mcp_server._OBSERVE_REQUIRES,
            ("act", "action"): mcp_server._ACT_REQUIRES,
            ("wait", "condition"): mcp_server._WAIT_REQUIRES,
            ("verify", "check"): mcp_server._VERIFY_REQUIRES,
        }
        for (tool, param), table in cases.items():
            enum = tools[tool].input_schema["properties"][param]["enum"]
            self.assertEqual(set(enum), set(table), f"{tool}.{param}")
        props = {
            ("observe", "image_format"): {"png", "jpeg"},
            ("act", "button"): {"left", "right", "middle"},
            ("batch", "on_error"): {"stop", "continue", "abort"},
        }
        for (tool, param), values in props.items():
            enum = tools[tool].input_schema["properties"][param]["enum"]
            self.assertEqual(set(enum), values, f"{tool}.{param}")

    def test_invalid_discriminator_is_rejected(self):
        result = self._call("observe", window_id="w1", mode="bogus")
        self.assertTrue(result.is_error)
        self.assertIn("mode", result.content[0].text)

    def test_missing_params_are_named_in_the_error(self):
        cases = [
            ("observe", {"mode": "find"}, "observe mode='find' requires window_id"),
            ("observe", {"mode": "children"}, "requires window_id, ref"),
            ("observe", {"mode": "screenshot_region", "left": 0}, "requires top, width, height"),
            ("act", {"action": "set_value", "window_id": "w1", "ref": "r"}, "requires value"),
            ("act", {"action": "drag", "start_x": 1}, "requires start_y, end_x, end_y"),
            ("act", {"action": "hotkey"}, "act action='hotkey' requires keys"),
            ("wait", {"condition": "state_change", "window_id": "w1"}, "ref, from_state"),
            ("wait", {"condition": "window"}, "wait condition='window' requires title"),
            ("verify", {"check": "value", "window_id": "w1", "ref": "r"}, "requires expected"),
        ]
        for tool, args, message in cases:
            with self.subTest(tool=tool, args=args):
                result = self._call(tool, **args)
                self.assertTrue(result.is_error)
                text = result.content[0].text
                self.assertIn(message, text)
                self.assertNotIn("AssertionError", text)

    def test_validation_runs_before_any_input(self):
        before = list(self.desktop.provider.calls)
        result = self._call("act", action="click", x=10)
        self.assertTrue(result.is_error)
        self.assertEqual(self.desktop.provider.calls, before)

    # ── Window management ────────────────────────────────────────────

    def test_list_windows(self):
        result = self._call("list_windows")
        self.assertFalse(result.is_error)
        text = result.content[0].text
        self.assertIn("Notepad", text)
        self.assertIn("Excel", text)

    def test_get_active_window(self):
        result = self._call("get_active_window")
        self.assertFalse(result.is_error)
        self.assertIn("Notepad", result.content[0].text)

    def test_activate_window(self):
        result = self._call("activate_window", window_id="w2")
        self.assertFalse(result.is_error)
        self.assertIn(("activate", "w2"), self.desktop.provider.calls)

    def test_unknown_window_errors(self):
        result = self._call("observe", window_id="nope", mode="tree")
        self.assertTrue(result.is_error)

    # ── observe ──────────────────────────────────────────────────────

    def test_observe_tree(self):
        result = self._call("observe", window_id="w2")
        self.assertFalse(result.is_error)
        self.assertIn("snapshot_id", result.content[0].text)
        self.assertIn("Save", result.content[0].text)

    def test_observe_find(self):
        result = self._call("observe", window_id="w2", mode="find", role="button", name="Save")
        self.assertFalse(result.is_error)
        self.assertIn("FileSave", result.content[0].text)

    def test_observe_children(self):
        found = self._call("observe", window_id="w2", mode="find", role="window")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("observe", window_id="w2", mode="children", ref=ref)
        self.assertFalse(result.is_error)
        kids = json.loads(result.content[0].text)
        self.assertTrue(any(k["name"] == "Save" for k in kids))
        self.assertTrue(all(k["ref"] for k in kids))

    def test_observe_info(self):
        found = self._call("observe", window_id="w1", mode="find", role="edit")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("observe", mode="info", ref=ref)
        self.assertFalse(result.is_error)
        self.assertIn("edit", result.content[0].text)

    def test_observe_screenshot(self):
        result = self._call("observe", mode="screenshot")
        self.assertFalse(result.is_error)
        block = result.content[0]
        self.assertEqual(block.type, "image")
        self.assertEqual(block.mime_type, "image/png")

    def test_observe_screenshot_window(self):
        result = self._call("observe", window_id="w2", mode="screenshot_window")
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].type, "image")
        self.assertIn(("screenshot", Rect(100, 100, 1000, 700)), self.desktop.provider.calls)

    def test_observe_screenshot_region(self):
        result = self._call(
            "observe", mode="screenshot_region", left=10, top=20, width=100, height=50
        )
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].type, "image")

    def test_observe_screenshot_defaults_to_1600_cap(self):
        result = self._call("observe", mode="screenshot")
        self.assertFalse(result.is_error)
        self.assertEqual(self.desktop.provider.screenshot_opts[-1]["max_width"], 1600)
        meta = json.loads(result.content[1].text)
        self.assertEqual(
            meta["image"]["source"], {"left": 0, "top": 0, "width": 800, "height": 600}
        )
        self.assertEqual(meta["image"]["scale"], 1.0)

    def test_observe_screenshot_region_unscaled_by_default(self):
        self._call("observe", mode="screenshot_region", left=0, top=0, width=100, height=50)
        self.assertEqual(self.desktop.provider.screenshot_opts[-1]["max_width"], 0)

    def test_observe_screenshot_window_jpeg_and_max_width(self):
        result = self._call(
            "observe",
            window_id="w2",
            mode="screenshot_window",
            image_format="jpeg",
            max_width=500,
            quality=60,
        )
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].mime_type, "image/jpeg")
        opts = self.desktop.provider.screenshot_opts[-1]
        self.assertEqual(opts, {"max_width": 500, "image_format": "jpeg", "quality": 60})
        meta = json.loads(result.content[1].text)
        self.assertAlmostEqual(meta["image"]["scale"], 0.5)
        self.assertEqual(meta["image"]["width"], 500)

    def test_observe_screenshot_explicit_zero_disables_cap(self):
        self._call("observe", mode="screenshot", max_width=0)
        self.assertEqual(self.desktop.provider.screenshot_opts[-1]["max_width"], 0)

    # ── act ──────────────────────────────────────────────────────────

    def test_act_click_element(self):
        found = self._call("observe", window_id="w2", mode="find", role="button", name="Save")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("act", action="click_element", window_id="w2", ref=ref)
        self.assertFalse(result.is_error)
        self.assertIn(
            ("click_element", ("button", "Save", "FileSave")), self.desktop.provider.calls
        )

    def test_act_set_value(self):
        found = self._call("observe", window_id="w1", mode="find", role="edit")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("act", action="set_value", window_id="w1", ref=ref, value="hi")
        self.assertFalse(result.is_error)
        self.assertIn(("set_value", ("edit", "", "15"), "hi"), self.desktop.provider.calls)

    def test_act_get_value(self):
        found = self._call("observe", window_id="w1", mode="find", role="edit")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("act", action="get_value", window_id="w1", ref=ref)
        self.assertFalse(result.is_error)
        self.assertIn("fake-value", result.content[0].text)

    def test_act_toggle_select_expand_collapse(self):
        found = self._call("observe", window_id="w2", mode="find", role="checkbox")
        ref = json.loads(found.content[0].text)[0]["ref"]
        for action in ("toggle", "select", "expand", "collapse"):
            result = self._call("act", action=action, window_id="w2", ref=ref)
            self.assertFalse(result.is_error, f"{action} failed")
        calls = self.desktop.provider.calls
        for action in ("toggle", "select", "expand", "collapse"):
            self.assertIn((action, ("checkbox", "Gridlines", "chkGrid")), calls)

    def test_act_input_actions(self):
        for action, args in [
            ("click", {"x": 1, "y": 2}),
            ("right_click", {"x": 1, "y": 2}),
            ("double_click", {"x": 1, "y": 2}),
            ("hotkey", {"keys": ["ctrl", "shift", "s"]}),
            ("type_text", {"text": "hi"}),
            ("keypress", {"key": "ctrl+s"}),
            ("scroll", {"x": 0, "y": 0, "dy": -3}),
            ("drag", {"start_x": 0, "start_y": 0, "end_x": 9, "end_y": 9}),
        ]:
            result = self._call("act", action=action, **args)
            self.assertFalse(result.is_error, f"{action} failed")

    def test_act_right_click_and_hotkey_forward_args(self):
        self._call("act", action="right_click", x=5, y=6)
        self.assertIn(("right_click", 5, 6), self.desktop.provider.calls)
        self._call("act", action="hotkey", keys=["ctrl", "s"])
        self.assertIn(("hotkey", ("ctrl", "s")), self.desktop.provider.calls)

    # ── act self-verification ────────────────────────────────────────

    def test_activate_window_reports_verified_focus(self):
        result = self._call("activate_window", window_id="w2", timeout=0.2)
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["active"])
        self.desktop.provider.w2_active = True
        result = self._call("activate_window", window_id="w2", timeout=0.2)
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["active"])
        self.assertEqual(payload["foreground"]["window_id"], "w2")

    def test_activate_window_reports_attempts_and_thief(self):
        result = self._call("activate_window", window_id="w2", timeout=0.05, attempts=2)
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["attempts"], 2)
        self.assertEqual(payload["foreground"]["title"], "Notepad")

    def test_activate_window_relocates_off_the_terminal_monitor(self):
        provider = self.desktop.provider
        provider.monitors = [
            Monitor(Rect(0, 0, 1920, 1080), True, "left"),
            Monitor(Rect(1920, 0, 1920, 1080), False, "right"),
        ]
        provider.terminal_window = "w1"
        result = self._call("activate_window", window_id="w2", timeout=0.05)
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["monitor"]["moved"])
        self.assertEqual(payload["monitor"]["monitor"]["left"], 1920)
        self.assertIn(("w2", Rect(2380, 190, 1000, 700)), provider.move_calls)

    def test_activate_window_can_keep_the_window_on_the_terminal_monitor(self):
        provider = self.desktop.provider
        provider.monitors = [
            Monitor(Rect(0, 0, 1920, 1080), True, "left"),
            Monitor(Rect(1920, 0, 1920, 1080), False, "right"),
        ]
        provider.terminal_window = "w1"
        result = self._call(
            "activate_window", window_id="w2", timeout=0.05, prefer_free_monitor=False
        )
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertNotIn("monitor", payload)
        self.assertEqual(provider.move_calls, [])

    def test_act_set_value_readback_passes(self):
        found = self._call("observe", window_id="w2", mode="find", role="edit", name="Title")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("act", action="set_value", window_id="w2", ref=ref, value="hi")
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["verification"]["performed"])
        self.assertTrue(payload["verification"]["passed"])

    def test_act_toggle_reports_verification_failure(self):
        found = self._call("observe", window_id="w2", mode="find", role="checkbox")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("act", action="toggle", window_id="w2", ref=ref)
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["verification"]["performed"])
        self.assertFalse(payload["verification"]["passed"])

    def test_act_input_refused_when_target_not_foreground(self):
        result = self._call("act", action="type_text", text="hi", window_id="w2")
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertFalse(payload["ok"])
        self.assertIn("NOT the foreground", payload["error"])
        self.assertEqual(payload["foreground"]["window_id"], "w1")

    def test_act_input_refused_when_no_active_window(self):
        w1 = self.desktop.provider.windows["w1"]
        self.desktop.provider.windows["w1"] = WindowInfo(
            w1.window_id, w1.title, w1.process_name, w1.rect, False, w1.is_visible
        )
        result = self._call("act", action="type_text", text="hi", window_id="w1")
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertFalse(payload["ok"])
        self.assertIn("no active window", payload["error"])

    def test_act_input_reports_delivered_to(self):
        result = self._call("act", action="type_text", text="hi")
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["delivered_to"]["window_id"], "w1")

    def test_act_input_reports_focus_change(self):
        self.desktop.provider.switch_focus_on_type = True
        result = self._call("act", action="type_text", text="hi")
        self.assertFalse(result.is_error)
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["focus_changed_to"]["window_id"], "w2")

    def test_act_unknown_action_errors(self):
        result = self._call("act", action="bogus")
        self.assertTrue(result.is_error)

    def test_act_reports_elapsed_ms(self):
        result = self._call("act", action="keypress", key="enter")
        payload = json.loads(result.content[0].text)
        self.assertIn("elapsed_ms", payload)

    def test_act_input_delivered_to_includes_focused_control(self):
        self.desktop.provider.focused = {
            "role": "edit",
            "name": "Release description",
            "automation_id": "release_body",
            "value": "draft",
        }
        result = self._call("act", action="keypress", key="enter")
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["delivered_to"]["focused"]["role"], "edit")

    def test_act_type_text_readback_verification(self):
        self.desktop.provider.focused = {
            "role": "edit",
            "name": "Release description",
            "automation_id": "release_body",
            "value": "",
        }
        result = self._call("act", action="type_text", text="line one\n- item A")
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["verification"]["performed"])
        self.assertTrue(payload["verification"]["passed"])
        # delivered_to is the pre-action snapshot of where input goes; the
        # readback proves the text landed there.
        self.assertEqual(payload["delivered_to"]["focused"]["automation_id"], "release_body")
        self.assertEqual(payload["delivered_to"]["focused"]["value"], "")
        self.assertEqual(payload["verification"]["after"], "line one\n- item A")
        # the focused control's own value changed — that is not a focus change
        self.assertNotIn("focus_changed_to", payload)

    def test_act_type_text_readback_failure_sets_ok_false(self):
        self.desktop.provider.focused = {
            "role": "edit",
            "name": "Release description",
            "automation_id": "release_body",
            "value": "",
        }
        self.desktop.provider.type_mangle = "h"
        result = self._call("act", action="type_text", text="hello")
        payload = json.loads(result.content[0].text)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["verification"]["performed"])
        self.assertFalse(payload["verification"]["passed"])

    def test_act_type_text_unverified_stays_ok(self):
        # No focused control / no value pattern: nothing to read back, ok stays true.
        result = self._call("act", action="type_text", text="hello")
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["verification"]["performed"])

    # ── per-tool timing + find budget ────────────────────────────────

    def test_observe_tree_reports_elapsed_ms(self):
        result = self._call("observe", window_id="w2")
        payload = json.loads(result.content[0].text)
        self.assertIn("elapsed_ms", payload)

    def test_observe_find_default_budget_is_deeper_than_tree(self):
        self.desktop.provider.capture_kwargs.clear()
        self._call("observe", window_id="w2", mode="find", role="button")
        last = self.desktop.provider.capture_kwargs[-1]
        self.assertEqual(last["max_depth"], 20)
        self.assertEqual(last["max_elements"], 3000)
        self._call("observe", window_id="w2")
        last = self.desktop.provider.capture_kwargs[-1]
        self.assertEqual(last["max_depth"], 8)
        self.assertEqual(last["max_elements"], 500)

    def test_observe_find_honors_explicit_budget(self):
        self._call("observe", window_id="w2", mode="find", role="button", max_depth=33)
        last = self.desktop.provider.capture_kwargs[-1]
        self.assertEqual(last["max_depth"], 33)
        self.assertEqual(last["max_elements"], 3000)

    def test_list_payloads_keep_their_shape(self):
        result = self._call("list_windows")
        payload = json.loads(result.content[0].text)
        self.assertIsInstance(payload, list)
        self.assertNotIn("elapsed_ms", payload[0])

    def test_screenshot_meta_carries_elapsed_ms(self):
        result = self._call("observe", mode="screenshot")
        meta = json.loads(result.content[1].text)
        self.assertIn("image", meta)
        self.assertIn("elapsed_ms", meta)

    def test_wait_and_verify_report_elapsed_ms(self):
        found = self._call("observe", window_id="w2", mode="find", role="button", name="Save")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("verify", check="visible", window_id="w2", ref=ref)
        payload = json.loads(result.content[0].text)
        self.assertTrue(payload["verified"])
        self.assertIn("elapsed_ms", payload)
        result = self._call("wait", condition="stable", window_id="w2", timeout=1, settle=0.05)
        payload = json.loads(result.content[0].text)
        self.assertIn("elapsed_ms", payload)

    # ── batch ────────────────────────────────────────────────────────

    def test_batch(self):
        found = self._call("observe", window_id="w1", mode="find", role="edit")
        ref = json.loads(found.content[0].text)[0]["ref"]
        steps = json.dumps(
            [
                {"action": "set_value", "ref": ref, "value": "batch test"},
                {"action": "get_value", "ref": ref},
            ]
        )
        result = self._call("batch", window_id="w1", steps=steps)
        self.assertFalse(result.is_error)
        parsed = json.loads(result.content[0].text)
        self.assertEqual(parsed["status"], "success")
        self.assertTrue(parsed["results"][0]["action_ok"])
        self.assertTrue(parsed["results"][1]["action_ok"])
        self.assertEqual(parsed["results"][1]["value"], "fake-value")

    def test_batch_accepts_steps_as_array(self):
        found = self._call("observe", window_id="w1", mode="find", role="edit")
        ref = json.loads(found.content[0].text)[0]["ref"]
        steps = [{"action": "get_value", "ref": ref}]
        result = self._call("batch", window_id="w1", steps=steps)
        self.assertFalse(result.is_error, result.content[0].text)
        parsed = json.loads(result.content[0].text)
        self.assertEqual(parsed["status"], "success")
        self.assertEqual(parsed["results"][0]["value"], "fake-value")

    def test_batch_rejects_non_array_steps(self):
        # The SDK rejects these during argument validation.
        for steps in ('{"action": "click"}', "[1, 2]"):
            result = self._call("batch", window_id="w1", steps=steps)
            self.assertTrue(result.is_error)
            self.assertIn("steps", result.content[0].text)
        self.assertEqual(mcp_server._parse_steps('[{"action": "click"}]'), [{"action": "click"}])
        for bad in ('{"action": "click"}', "[1]", [1]):
            with self.assertRaisesRegex(ValueError, "steps must be a JSON array"):
                mcp_server._parse_steps(bad)  # type: ignore[arg-type]

    def test_batch_auto_verify_param(self):
        found = self._call("observe", window_id="w2", mode="find", role="checkbox")
        ref = json.loads(found.content[0].text)[0]["ref"]
        steps = json.dumps([{"action": "toggle", "ref": ref}])
        result = self._call("batch", window_id="w2", steps=steps, auto_verify=True)
        self.assertFalse(result.is_error)
        parsed = json.loads(result.content[0].text)
        self.assertEqual(parsed["status"], "failed")
        self.assertEqual(parsed["results"][0]["status"], "verification_failed")
        self.assertTrue(parsed["results"][0]["verification"]["performed"])

    def test_batch_dynamic_refs_via_mcp(self):
        found = self._call("observe", window_id="w2", mode="find", role="button", name="Save")
        ref = json.loads(found.content[0].text)[0]["ref"]
        steps = json.dumps(
            [
                {"action": "click_element", "ref": ref, "as": "save"},
                {"action": "get_value", "ref": "$save"},
            ]
        )
        result = self._call("batch", window_id="w2", steps=steps)
        self.assertFalse(result.is_error)
        parsed = json.loads(result.content[0].text)
        self.assertEqual(parsed["status"], "success")
        self.assertEqual(parsed["results"][0]["captured"], "save")
        self.assertEqual(parsed["results"][1]["value"], "fake-value")

    def test_batch_input_focus_enforced(self):
        steps = json.dumps([{"action": "type_text", "text": "hi"}])
        result = self._call("batch", window_id="w2", steps=steps)
        self.assertFalse(result.is_error)
        parsed = json.loads(result.content[0].text)
        self.assertEqual(parsed["status"], "failed")
        self.assertIn("input would be delivered", parsed["results"][0]["error"])

    # ── wait ─────────────────────────────────────────────────────────

    def test_wait_element(self):
        result = self._call("wait", condition="element", window_id="w2", role="button", name="Save")
        self.assertFalse(result.is_error)
        self.assertIn("Save", result.content[0].text)

    def test_wait_hidden(self):
        found = self._call("observe", window_id="w2", mode="find", role="checkbox")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("wait", condition="hidden", window_id="w2", ref=ref, timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIs(json.loads(result.content[0].text)["hidden"], False)

    def test_wait_enabled(self):
        found = self._call("observe", window_id="w2", mode="find", role="checkbox")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("wait", condition="enabled", window_id="w2", ref=ref, timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIs(json.loads(result.content[0].text)["enabled"], True)

    def test_wait_state_change(self):
        found = self._call("observe", window_id="w2", mode="find", role="checkbox")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call(
            "wait",
            condition="state_change",
            window_id="w2",
            ref=ref,
            from_state="unchecked",
            to_state="checked",
            timeout=0.2,
        )
        self.assertFalse(result.is_error)

    def test_wait_stable(self):
        result = self._call("wait", condition="stable", window_id="w2", timeout=0.5, settle=0.1)
        self.assertFalse(result.is_error)
        self.assertIs(json.loads(result.content[0].text)["stable"], True)

    def test_wait_active(self):
        result = self._call("wait", condition="active", window_id="w2", timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIs(json.loads(result.content[0].text)["active"], False)

    def test_wait_window(self):
        result = self._call("wait", condition="window", title="excel", timeout=0.5)
        self.assertFalse(result.is_error)
        self.assertIn("Excel", result.content[0].text)

    def test_wait_window_timeout(self):
        result = self._call("wait", condition="window", title="nope", timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIn("error", result.content[0].text)

    def test_wait_window_closed(self):
        result = self._call("wait", condition="window_closed", window_id="w2", timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIs(json.loads(result.content[0].text)["closed"], False)

    def test_wait_unknown_condition_errors(self):
        result = self._call("wait", condition="bogus")
        self.assertTrue(result.is_error)

    # ── verify ───────────────────────────────────────────────────────

    def test_verify_value(self):
        found = self._call("observe", window_id="w1", mode="find", role="edit")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("verify", check="value", window_id="w1", ref=ref, expected="fake-value")
        self.assertFalse(result.is_error)
        self.assertIn("true", result.content[0].text)

    def test_verify_state(self):
        found = self._call("observe", window_id="w2", mode="find", role="checkbox")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("verify", check="state", window_id="w2", ref=ref, state="unchecked")
        self.assertFalse(result.is_error)
        self.assertIn("true", result.content[0].text)

    def test_verify_visible(self):
        found = self._call("observe", window_id="w2", mode="find", role="button", name="Save")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("verify", check="visible", window_id="w2", ref=ref)
        self.assertFalse(result.is_error)

    def test_verify_focus(self):
        found = self._call("observe", window_id="w2", mode="find", role="edit", name="Title")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("verify", check="focus", window_id="w2", ref=ref)
        self.assertFalse(result.is_error)
        self.assertFalse(json.loads(result.content[0].text)["verified"])
        self._call("act", action="click_element", window_id="w2", ref=ref)
        result = self._call("verify", check="focus", window_id="w2", ref=ref)
        self.assertFalse(result.is_error)
        self.assertTrue(json.loads(result.content[0].text)["verified"])

    def test_verify_unknown_check_errors(self):
        result = self._call("verify", check="bogus", window_id="w2", ref="x")
        self.assertTrue(result.is_error)


if __name__ == "__main__":
    unittest.main()
