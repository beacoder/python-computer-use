from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from computer_use.core.desktop import Desktop
from computer_use.mcp import server as mcp_server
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
        self.assertEqual(len(tools), 15)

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
        result = self._call("screenshot", left=10, top=20, width=100, height=50)
        self.assertFalse(result.is_error)
        self.assertEqual(result.content[0].type, "image")

    def test_input_tools(self):
        for name, args in [
            ("click", {"x": 1, "y": 2}),
            ("type_text", {"text": "hi"}),
            ("keypress", {"key": "ctrl+s"}),
            ("scroll", {"x": 0, "y": 0, "dy": -3}),
            ("drag", {"start_x": 0, "start_y": 0, "end_x": 9, "end_y": 9}),
        ]:
            result = self._call(name, **args)
            self.assertFalse(result.is_error, f"{name} failed")

    def test_unknown_window_errors(self):
        result = self._call("get_window_info", window_id="nope")
        self.assertTrue(result.is_error)


if __name__ == "__main__":
    unittest.main()
