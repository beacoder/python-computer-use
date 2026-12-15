from __future__ import annotations

import unittest

from python_computer_use.core.desktop import Desktop
from python_computer_use.core.locator import Locator
from python_computer_use.core.state import StateManager
from python_computer_use.core.types import Element, Point, Rect, Screenshot, WindowInfo
from python_computer_use.providers.base import (
    DesktopProvider,
    ElementNotFoundError,
    StaleRefError,
)


class FakeProvider(DesktopProvider):
    def __init__(self) -> None:
        self.windows = {
            "w1": WindowInfo("w1", "Notepad", "notepad.exe", Rect(0, 0, 800, 600), True, True),
            "w2": WindowInfo("w2", "Excel", "excel.exe", Rect(100, 100, 1000, 700), False, True),
        }
        self.tree: dict[str, list[Element]] = {
            "w1": [
                Element(
                    "x",
                    "window",
                    "Notepad",
                    "",
                    True,
                    Rect(0, 0, 800, 600),
                    None,
                    "w1",
                    ("window", "Notepad", ""),
                ),
                Element(
                    "x",
                    "edit",
                    "",
                    "15",
                    True,
                    Rect(0, 30, 800, 500),
                    None,
                    "w1",
                    ("edit", "", "15"),
                ),
            ],
            "w2": [
                Element(
                    "x",
                    "window",
                    "Excel",
                    "",
                    True,
                    Rect(100, 100, 1000, 700),
                    None,
                    "w2",
                    ("window", "Excel", ""),
                ),
                Element(
                    "x",
                    "button",
                    "Save",
                    "FileSave",
                    True,
                    Rect(10, 10, 60, 20),
                    None,
                    "w2",
                    ("button", "Save", "FileSave"),
                ),
                Element(
                    "x",
                    "button",
                    "Undo",
                    "",
                    True,
                    Rect(80, 10, 60, 20),
                    None,
                    "w2",
                    ("button", "Undo", ""),
                ),
                Element(
                    "x",
                    "checkbox",
                    "Gridlines",
                    "chkGrid",
                    True,
                    Rect(10, 40, 120, 20),
                    None,
                    "w2",
                    ("checkbox", "Gridlines", "chkGrid"),
                    patterns=("toggle",),
                    states=("unchecked",),
                ),
            ],
        }
        self.calls: list[tuple] = []

    @property
    def platform_name(self) -> str:
        return "fake"

    def list_windows(self):
        return list(self.windows.values())

    def get_active_window(self):
        for w in self.windows.values():
            if w.is_active:
                return w
        return None

    def get_window_info(self, window_id):
        return self.windows[window_id]

    def activate_window(self, window_id):
        self.calls.append(("activate", window_id))

    def capture_tree(self, window_id, **_kw):
        # return fresh copies so ref assignment doesn't mutate the fixture
        return [
            Element(
                "",
                e.role,
                e.name,
                e.automation_id,
                e.enabled,
                e.rect,
                None,
                window_id,
                e.identity,
                patterns=e.patterns,
                value=e.value,
                states=e.states,
                help_text=e.help_text,
                offscreen=e.offscreen,
            )
            for e in self.tree[window_id]
        ]

    def click_element(self, element):
        self.calls.append(("click_element", element.identity))

    def set_value(self, element, value):
        self.calls.append(("set_value", element.identity, value))

    def get_value(self, element):
        self.calls.append(("get_value", element.identity))
        return "fake-value"

    def toggle(self, element):
        self.calls.append(("toggle", element.identity))

    def select(self, element):
        self.calls.append(("select", element.identity))

    def expand(self, element):
        self.calls.append(("expand", element.identity))

    def collapse(self, element):
        self.calls.append(("collapse", element.identity))

    def get_children(self, element):
        self.calls.append(("get_children", element.identity))
        # Direct children of the window root in the fixture tree.
        return [
            Element(
                "",
                e.role,
                e.name,
                e.automation_id,
                e.enabled,
                e.rect,
                element.ref,
                element.window_id,
                e.identity,
                patterns=e.patterns,
                value=e.value,
                states=e.states,
                help_text=e.help_text,
                offscreen=e.offscreen,
            )
            for e in self.tree[element.window_id]
            if e.role != "window"
        ]

    def screenshot(self, region=None):
        r = region or Rect(0, 0, 800, 600)
        return Screenshot(b"png", r)

    def click(self, x, y, *, button="left"):
        self.calls.append(("click", x, y, button))

    def double_click(self, x, y):
        self.calls.append(("double_click", x, y))

    def right_click(self, x, y):
        self.calls.append(("right_click", x, y))

    def hotkey(self, *keys):
        self.calls.append(("hotkey", keys))

    def drag(self, start, end, *, button="left"):
        self.calls.append(("drag", start, end, button))

    def type_text(self, text):
        self.calls.append(("type_text", text))

    def press_key(self, key):
        self.calls.append(("press_key", key))

    def scroll(self, x, y, *, dx=0, dy=0):
        self.calls.append(("scroll", x, y, dx, dy))


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.desktop = Desktop(FakeProvider())

    def test_list_and_connect(self):
        ws = self.desktop.list_windows()
        self.assertEqual([w.title for w in ws], ["Notepad", "Excel"])
        excel = self.desktop.connect("excel")
        self.assertEqual(excel.window_id, "w2")
        with self.assertRaises(ElementNotFoundError):
            self.desktop.connect("word")

    def test_observe_assigns_refs(self):
        excel = self.desktop.connect("Excel")
        result = excel.observe()
        self.assertTrue(result["snapshot_id"].startswith("snap_"))
        self.assertEqual(result["element_count"], 4)
        names = [e["name"] for e in result["elements"]]
        self.assertIn("Save", names)
        refs = [e["ref"] for e in result["elements"]]
        self.assertEqual(len(set(refs)), 4)
        chk = next(e for e in result["elements"] if e["role"] == "checkbox")
        self.assertEqual(chk["patterns"], ["toggle"])
        self.assertEqual(chk["states"], ["unchecked"])

    def test_find_and_click_revalidates(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        self.assertEqual(handle.element.role, "button")
        handle.click()
        self.assertIn(
            ("click_element", ("button", "Save", "FileSave")), self.desktop.provider.calls
        )

    def test_find_ambiguous_raises(self):
        excel = self.desktop.connect("Excel")
        with self.assertRaises(LookupError):
            excel.find(role="button")

    def test_stale_ref_detected(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        # UI changes: Save button disappears
        self.desktop.provider.tree["w2"] = [
            e for e in self.desktop.provider.tree["w2"] if e.name != "Save"
        ]
        with self.assertRaises(StaleRefError):
            handle.click()

    def test_set_value(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        handle.set_value("hello")
        self.assertIn(("set_value", ("edit", "", "15"), "hello"), self.desktop.provider.calls)

    def test_get_value(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        self.assertEqual(handle.get_value(), "fake-value")
        self.assertIn(("get_value", ("edit", "", "15")), self.desktop.provider.calls)

    def test_toggle_select_expand_collapse(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        chk.toggle()
        self.assertIn(("toggle", ("checkbox", "Gridlines", "chkGrid")), self.desktop.provider.calls)
        # select/expand/collapse go through the same handle path
        for action in ("select", "expand", "collapse"):
            getattr(chk, action)()
            self.assertIn(
                (action, ("checkbox", "Gridlines", "chkGrid")), self.desktop.provider.calls
            )

    def test_wait_for_element(self):
        excel = self.desktop.connect("Excel")
        handle = excel.wait_for_element(role="button", name="Save", timeout=2.0)
        self.assertEqual(handle.element.role, "button")

    def test_wait_for_element_timeout(self):
        from python_computer_use.providers.base import WaitTimeout

        excel = self.desktop.connect("Excel")
        with self.assertRaises(WaitTimeout):
            excel.wait_for_element(role="button", name="Nonexistent", timeout=0.5)

    def test_verify_value(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        self.assertTrue(notepad.verify_value(handle, "fake-value"))
        self.assertFalse(notepad.verify_value(handle, "wrong"))

    def test_verify_state(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        self.assertTrue(excel.verify_state(chk, "unchecked"))
        self.assertFalse(excel.verify_state(chk, "checked"))

    def test_verify_visible(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        self.assertTrue(excel.verify_visible(handle))

    def test_batch(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        results = notepad.batch(
            [
                {"action": "set_value", "ref": ref, "value": "batch1"},
                {"action": "get_value", "ref": ref},
                {"action": "click", "ref": ref},
            ]
        )
        self.assertTrue(results[0]["ok"])
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["value"], "fake-value")
        self.assertTrue(results[2]["ok"])

    def test_batch_error_continues(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        results = notepad.batch(
            [
                {"action": "set_value", "ref": ref, "value": "ok"},
                {"action": "bogus", "ref": ref},
                {"action": "get_value", "ref": ref},
            ]
        )
        self.assertTrue(results[0]["ok"])
        self.assertFalse(results[1]["ok"])
        self.assertIn("Unknown batch action", results[1]["error"])
        self.assertTrue(results[2]["ok"])

    def test_retry(self):
        from python_computer_use.providers.base import retry

        calls = [0]

        def flaky():
            calls[0] += 1
            if calls[0] < 3:
                raise ValueError("transient")
            return "ok"

        self.assertEqual(retry(flaky, attempts=5, delay=0.01), "ok")
        self.assertEqual(calls[0], 3)

    def test_retry_exhausted(self):
        from python_computer_use.providers.base import retry

        def always_fail():
            raise RuntimeError("permanent")

        with self.assertRaises(RuntimeError):
            retry(always_fail, attempts=2, delay=0.01)

    def test_element_handle_repr(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        self.assertIn("button", repr(handle))
        self.assertIn("Save", repr(handle))

    def test_click_ref(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        excel.click_ref(handle.element.ref)
        self.assertIn(
            ("click_element", ("button", "Save", "FileSave")), self.desktop.provider.calls
        )

    def test_window_screenshot(self):
        excel = self.desktop.connect("Excel")
        shot = excel.screenshot()
        self.assertEqual(shot.png_bytes, b"png")

    def test_wait_for_value(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        self.assertTrue(notepad.wait_for_value(handle, "fake-value", timeout=1.0))
        self.assertFalse(notepad.wait_for_value(handle, "wrong", timeout=0.3, interval=0.1))

    def test_wait_for_state(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        self.assertTrue(excel.wait_for_state(chk, "unchecked", timeout=1.0))
        self.assertFalse(excel.wait_for_state(chk, "checked", timeout=0.3, interval=0.1))

    def test_verify_stale_ref_returns_false(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        self.desktop.provider.tree["w2"] = [
            e for e in self.desktop.provider.tree["w2"] if e.name != "Save"
        ]
        self.assertFalse(excel.verify_value(handle, "anything"))
        self.assertFalse(excel.verify_state(handle, "selected"))
        self.assertFalse(excel.verify_visible(handle))

    def test_batch_verify(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        results = notepad.batch(
            [
                {
                    "action": "set_value",
                    "ref": ref,
                    "value": "x",
                    "verify": "value",
                    "expected": "fake-value",
                },
                {"action": "click", "ref": ref, "verify": "visible"},
            ]
        )
        self.assertTrue(results[0]["ok"])
        self.assertTrue(results[0]["verified"])
        self.assertTrue(results[1]["ok"])
        self.assertTrue(results[1]["verified"])

    def test_batch_verify_state(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        results = excel.batch(
            [
                {
                    "action": "toggle",
                    "ref": chk.element.ref,
                    "verify": "state",
                    "expected": "unchecked",
                },
            ]
        )
        self.assertTrue(results[0]["ok"])
        self.assertTrue(results[0]["verified"])

    def test_batch_unknown_ref(self):
        notepad = self.desktop.connect("Notepad")
        results = notepad.batch([{"action": "click", "ref": "nope"}])
        self.assertFalse(results[0]["ok"])
        self.assertIn("Unknown ref", results[0]["error"])

    def test_locator_filters(self):
        excel = self.desktop.connect("Excel")
        els = excel.find_all(role="button")
        self.assertEqual(len(els), 2)
        snap_ids = list(self.desktop.state._snapshots)
        snap = self.desktop.state.get_snapshot(max(snap_ids, key=lambda s: int(s.split("_")[1])))
        loc = Locator(snap.elements)
        self.assertEqual(len(loc.find(role="button", enabled=True)), 2)
        self.assertEqual(len(loc.find(role="button", name="Undo")), 1)

    def test_raw_input_passthrough(self):
        d = self.desktop
        d.click(10, 20)
        d.type_text("hi")
        d.press_key("ctrl+s")
        d.drag(Point(0, 0), Point(5, 5))
        d.scroll(100, 100, dy=-3)
        calls = d.provider.calls
        self.assertIn(("click", 10, 20, "left"), calls)
        self.assertIn(("type_text", "hi"), calls)
        self.assertIn(("press_key", "ctrl+s"), calls)
        self.assertTrue(any(c[0] == "drag" for c in calls))
        self.assertIn(("scroll", 100, 100, 0, -3), calls)

    def test_right_click_and_hotkey_passthrough(self):
        d = self.desktop
        d.right_click(7, 8)
        d.hotkey("ctrl", "shift", "s")
        calls = d.provider.calls
        self.assertIn(("right_click", 7, 8), calls)
        self.assertIn(("hotkey", ("ctrl", "shift", "s")), calls)

    def test_element_children(self):
        w = self.desktop.connect("Excel")
        root = w.find(role="window")
        kids = root.children()
        self.assertTrue(kids)
        self.assertTrue(all(k.element.ref for k in kids))
        self.assertTrue(any(k.element.name == "Save" for k in kids))
        self.assertIn(("get_children", ("window", "Excel", "")), self.desktop.provider.calls)

    def test_screenshot(self):
        shot = self.desktop.screenshot()
        self.assertEqual(shot.png_bytes, b"png")
        self.assertEqual(shot.width, 800)

    def test_state_prune(self):
        sm = StateManager()
        snap = sm.new_snapshot("w1", [])
        snap.created_at -= 1000
        sm.prune(max_age=300)
        self.assertNotIn(snap.snapshot_id, sm._snapshots)

    def test_wait_until(self):
        excel = self.desktop.connect("Excel")
        self.assertTrue(excel.wait_until(lambda w: True, timeout=1))
        self.assertFalse(excel.wait_until(lambda w: False, timeout=0.3, interval=0.1))

    def test_get_element_unknown(self):
        with self.assertRaises(KeyError):
            self.desktop.state.get_element("nope")
        with self.assertRaises(KeyError):
            self.desktop.state.get_snapshot("nope")

    def test_create_provider(self):
        import platform

        from python_computer_use.providers import create_provider
        from python_computer_use.providers.base import ProviderError

        if platform.system() == "Windows":
            self.assertIsInstance(create_provider().platform_name, str)
        else:
            with self.assertRaises(ProviderError):
                create_provider()

    def test_create_provider_unsupported_platforms(self):
        from unittest.mock import patch

        from python_computer_use.providers import create_provider
        from python_computer_use.providers.base import ProviderError

        for system, expected in (
            ("Darwin", "macOS"),
            ("Linux", "Linux"),
            ("FreeBSD", "FreeBSD"),
        ):
            with patch("platform.system", return_value=system):
                with self.assertRaises(ProviderError) as ctx:
                    create_provider()
                self.assertIn(expected, str(ctx.exception))

    def test_main_module_help(self):
        import subprocess
        import sys

        out = subprocess.run(
            [sys.executable, "-m", "python_computer_use", "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(out.returncode, 0)
        self.assertIn("observe", out.stdout)


if __name__ == "__main__":
    unittest.main()
