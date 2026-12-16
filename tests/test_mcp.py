from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace

from python_computer_use.core.desktop import Desktop
from python_computer_use.core.types import Rect
from python_computer_use.mcp import server as mcp_server
from tests.test_core import FakeProvider


class McpServerTests(unittest.TestCase):
    def setUp(self):
        self._saved = mcp_server._desktop
        mcp_server._desktop = Desktop(FakeProvider())

    def tearDown(self):
        mcp_server._desktop = self._saved

    def _call(self, tool_name: str, **args):
        from mcp.server.mcpserver.exceptions import UnexpectedToolError

        srv = mcp_server.build_server()
        tools = {t.name: t for t in asyncio.run(srv.list_tools())}
        self.assertIn(tool_name, tools, f"tool {tool_name} not registered")
        try:
            return asyncio.run(srv.call_tool(tool_name, args))
        except UnexpectedToolError as exc:
            # SDK surfaces tool crashes as UnexpectedToolError; the wire
            # result would be is_error=True with this message.
            return SimpleNamespace(is_error=True, content=[SimpleNamespace(text=str(exc))])

    def test_tool_count(self):
        srv = mcp_server.build_server()
        tools = asyncio.run(srv.list_tools())
        self.assertEqual(len(tools), 38)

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

    @property
    def desktop(self):
        return mcp_server._desktop

    def test_observe(self):
        result = self._call("observe", window_id="w2")
        self.assertFalse(result.is_error)
        self.assertIn("snapshot_id", result.content[0].text)
        self.assertIn("Save", result.content[0].text)

    def test_find_elements(self):
        result = self._call("find_elements", window_id="w2", role="button", name="Save")
        self.assertFalse(result.is_error)
        self.assertIn("FileSave", result.content[0].text)

    def test_click_element(self):
        find = self._call("find_elements", window_id="w2", role="button", name="Save")
        import json

        el = json.loads(find.content[0].text)[0]
        result = self._call("click_element", window_id="w2", ref=el["ref"])
        self.assertFalse(result.is_error)
        self.assertIn(
            ("click_element", ("button", "Save", "FileSave")), self.desktop.provider.calls
        )

    def test_set_value_and_element_info(self):
        import json

        find = self._call("find_elements", window_id="w1", role="edit")
        el = json.loads(find.content[0].text)[0]
        result = self._call("set_value", window_id="w1", ref=el["ref"], value="hi")
        self.assertFalse(result.is_error)
        self.assertIn(("set_value", ("edit", "", "15"), "hi"), self.desktop.provider.calls)
        info = self._call("get_element_info", ref=el["ref"])
        self.assertFalse(info.is_error)
        self.assertIn("edit", info.content[0].text)

    def test_screenshot_returns_image(self):
        result = self._call("screenshot")
        self.assertFalse(result.is_error)
        block = result.content[0]
        self.assertEqual(block.type, "image")
        self.assertEqual(block.mime_type, "image/png")

    def test_screenshot_region(self):
        result = self._call("screenshot_region", left=10, top=20, width=100, height=50)
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].type, "image")

    def test_screenshot_window(self):
        result = self._call("screenshot_window", window_id="w2")
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].type, "image")
        self.assertIn(("screenshot", Rect(100, 100, 1000, 700)), self.desktop.provider.calls)

    def test_wait_tools(self):
        import json

        find = self._call("find_elements", window_id="w2", role="checkbox")
        ref = json.loads(find.content[0].text)[0]["ref"]
        result = self._call("wait_for_hidden", window_id="w2", ref=ref, timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIn('"hidden": false', result.content[0].text)
        result = self._call("wait_for_enabled", window_id="w2", ref=ref, timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIn('"enabled": true', result.content[0].text)
        result = self._call(
            "wait_for_state_change",
            window_id="w2",
            ref=ref,
            from_state="unchecked",
            to_state="checked",
            timeout=0.2,
        )
        self.assertFalse(result.is_error)
        result = self._call("wait_for_stable", window_id="w2", timeout=0.5, settle=0.1)
        self.assertFalse(result.is_error)
        self.assertIn('"stable": true', result.content[0].text)
        result = self._call("wait_for_active", window_id="w2", timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIn('"active": false', result.content[0].text)
        result = self._call("wait_for_window", title="excel", timeout=0.5)
        self.assertFalse(result.is_error)
        self.assertIn("Excel", result.content[0].text)
        result = self._call("wait_for_window", title="nope", timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIn("error", result.content[0].text)
        result = self._call("wait_for_window_closed", window_id="w2", timeout=0.2)
        self.assertFalse(result.is_error)
        self.assertIn('"closed": false', result.content[0].text)

    def test_input_tools(self):
        for name, args in [
            ("click", {"x": 1, "y": 2}),
            ("right_click", {"x": 1, "y": 2}),
            ("double_click", {"x": 1, "y": 2}),
            ("hotkey", {"keys": ["ctrl", "shift", "s"]}),
            ("type_text", {"text": "hi"}),
            ("keypress", {"key": "ctrl+s"}),
            ("scroll", {"x": 0, "y": 0, "dy": -3}),
            ("drag", {"start_x": 0, "start_y": 0, "end_x": 9, "end_y": 9}),
        ]:
            result = self._call(name, **args)
            self.assertFalse(result.is_error, f"{name} failed")

    def test_right_click_and_hotkey_forward_args(self):
        self._call("right_click", x=5, y=6)
        self.assertIn(("right_click", 5, 6), self.desktop.provider.calls)
        self._call("hotkey", keys=["ctrl", "s"])
        self.assertIn(("hotkey", ("ctrl", "s")), self.desktop.provider.calls)

    def test_get_children(self):
        found = self._call("find_elements", window_id="w2", role="window")
        ref = json.loads(found.content[0].text)[0]["ref"]
        result = self._call("get_children", window_id="w2", ref=ref)
        self.assertFalse(result.is_error)
        kids = json.loads(result.content[0].text)
        self.assertTrue(any(k["name"] == "Save" for k in kids))
        self.assertTrue(all(k["ref"] for k in kids))

    def test_unknown_window_errors(self):
        result = self._call("get_window_info", window_id="nope")
        self.assertTrue(result.is_error)

    def test_get_value(self):
        import json

        find = self._call("find_elements", window_id="w1", role="edit")
        el = json.loads(find.content[0].text)[0]
        result = self._call("get_value", window_id="w1", ref=el["ref"])
        self.assertFalse(result.is_error)
        self.assertIn("fake-value", result.content[0].text)

    def test_toggle_select_expand_collapse(self):
        import json

        find = self._call("find_elements", window_id="w2", role="checkbox")
        el = json.loads(find.content[0].text)[0]
        for tool in ("toggle_element", "select_element", "expand_element", "collapse_element"):
            result = self._call(tool, window_id="w2", ref=el["ref"])
            self.assertFalse(result.is_error, f"{tool} failed")
        calls = self.desktop.provider.calls
        for action in ("toggle", "select", "expand", "collapse"):
            self.assertIn((action, ("checkbox", "Gridlines", "chkGrid")), calls)

    def test_wait_for_element(self):
        result = self._call("wait_for_element", window_id="w2", role="button", name="Save")
        self.assertFalse(result.is_error)
        self.assertIn("Save", result.content[0].text)

    def test_verify_value(self):
        import json

        find = self._call("find_elements", window_id="w1", role="edit")
        el = json.loads(find.content[0].text)[0]
        result = self._call("verify_value", window_id="w1", ref=el["ref"], expected="fake-value")
        self.assertFalse(result.is_error)
        self.assertIn("true", result.content[0].text)

    def test_verify_state(self):
        import json

        find = self._call("find_elements", window_id="w2", role="checkbox")
        el = json.loads(find.content[0].text)[0]
        result = self._call("verify_state", window_id="w2", ref=el["ref"], state="unchecked")
        self.assertFalse(result.is_error)
        self.assertIn("true", result.content[0].text)

    def test_verify_visible(self):
        import json

        find = self._call("find_elements", window_id="w2", role="button", name="Save")
        el = json.loads(find.content[0].text)[0]
        result = self._call("verify_visible", window_id="w2", ref=el["ref"])
        self.assertFalse(result.is_error)

    def test_batch(self):
        import json

        find = self._call("find_elements", window_id="w1", role="edit")
        el = json.loads(find.content[0].text)[0]
        steps = json.dumps(
            [
                {"action": "set_value", "ref": el["ref"], "value": "batch test"},
                {"action": "get_value", "ref": el["ref"]},
            ]
        )
        result = self._call("batch", window_id="w1", steps=steps)
        self.assertFalse(result.is_error)
        parsed = json.loads(result.content[0].text)
        self.assertTrue(parsed[0]["ok"])
        self.assertTrue(parsed[1]["ok"])
        self.assertEqual(parsed[1]["value"], "fake-value")


if __name__ == "__main__":
    unittest.main()
