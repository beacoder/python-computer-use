from __future__ import annotations

import sys
import unittest
from unittest.mock import patch

from python_computer_use.core.desktop import Desktop
from python_computer_use.core.locator import Locator
from python_computer_use.core.state import StateManager
from python_computer_use.core.types import (
    Element,
    Point,
    Rect,
    Screenshot,
    TreeCapture,
    WindowInfo,
)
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
        self.truncated = False
        self.save_enabled = True
        self.chk_states = None  # None -> fixture default; else used verbatim
        self.w2_active = False
        self.window_gone = False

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
        if self.window_gone and window_id == "w2":
            raise ElementNotFoundError(f"Window {window_id} not found or hidden")
        info = self.windows[window_id]
        if window_id == "w2":
            info = WindowInfo(
                info.window_id,
                info.title,
                info.process_name,
                info.rect,
                self.w2_active,
                info.is_visible,
            )
        return info

    def activate_window(self, window_id):
        self.calls.append(("activate", window_id))

    def capture_tree(self, window_id, **_kw):
        # return fresh copies so ref assignment doesn't mutate the fixture
        copies = []
        for e in self.tree[window_id]:
            enabled = e.enabled
            states = e.states
            if e.identity == ("button", "Save", "FileSave"):
                enabled = self.save_enabled
            if e.identity == ("checkbox", "Gridlines", "chkGrid") and self.chk_states is not None:
                states = self.chk_states
            copies.append(
                Element(
                    "",
                    e.role,
                    e.name,
                    e.automation_id,
                    enabled,
                    e.rect,
                    None,
                    window_id,
                    e.identity,
                    patterns=e.patterns,
                    value=e.value,
                    states=states,
                    help_text=e.help_text,
                    offscreen=e.offscreen,
                )
            )
        # Mirror the real provider: link children to their parent object
        # before refs exist; StateManager resolves _parent in a second pass.
        for c in copies:
            if c.role != "window":
                c._parent = next(e for e in copies if e.role == "window")
        return TreeCapture(elements=copies, truncated=self.truncated)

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
        self.calls.append(("screenshot", region))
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

    def test_observe_parent_refs_resolved(self):
        # P0-1: parent_ref must carry the parent's REAL ref, not "".
        excel = self.desktop.connect("Excel")
        result = excel.observe()
        els = result["elements"]
        win = next(e for e in els if e["role"] == "window")
        children = [e for e in els if e["role"] != "window"]
        self.assertTrue(children)
        for c in children:
            self.assertEqual(c["parent_ref"], win["ref"])

    def test_cross_window_ref_rejected(self):
        # P0-3: a ref from window A must not resolve against window B,
        # even when B happens to contain an element with the same identity.
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        excel = self.desktop.connect("Excel")
        # Give Excel an element with the same identity as Notepad's edit.
        excel._provider.tree["w2"].append(
            Element(
                "x",
                "edit",
                "",
                "15",
                True,
                Rect(0, 0, 10, 10),
                None,
                "w2",
                ("edit", "", "15"),
            )
        )
        with self.assertRaises(StaleRefError):
            excel._state.resolve(handle.element.ref, "w2", lambda: excel._capture())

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
        result = notepad.batch(
            [
                {"action": "set_value", "ref": ref, "value": "batch1"},
                {"action": "get_value", "ref": ref},
                {"action": "click_element", "ref": ref},
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["total_steps"], 3)
        self.assertTrue(result["results"][0]["action_ok"])
        self.assertTrue(result["results"][1]["action_ok"])
        self.assertEqual(result["results"][1]["value"], "fake-value")
        self.assertTrue(result["results"][2]["action_ok"])

    def test_batch_error_continues(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {"action": "set_value", "ref": ref, "value": "ok"},
                {"action": "click_element", "ref": "bad_ref"},
                {"action": "get_value", "ref": ref},
            ],
            on_error="continue",
        )
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["results"][0]["action_ok"])
        self.assertFalse(result["results"][1]["action_ok"])
        self.assertTrue(result["results"][2]["action_ok"])

    def test_batch_stop_on_error(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {"action": "set_value", "ref": ref, "value": "ok"},
                {"action": "click_element", "ref": "bad_ref"},
                {"action": "get_value", "ref": ref},
            ],
            on_error="stop",
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["completed_steps"], 2)
        self.assertEqual(len(result["results"]), 2)

    def test_batch_abort_on_error(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {"action": "set_value", "ref": ref, "value": "ok"},
                {"action": "click_element", "ref": "bad_ref"},
                {"action": "get_value", "ref": ref},
            ],
            on_error="abort",
        )
        self.assertEqual(result["status"], "aborted")
        self.assertEqual(result["results"][2]["status"], "skipped")

    def test_batch_pre_validation(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch(
            [
                {"action": "set_value", "ref": "e1"},
                {"action": "unknown_action"},
                {"action": "click_element"},
            ]
        )
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["validation_errors"])
        self.assertEqual(result["completed_steps"], 0)

    def test_batch_non_dict_step_safe(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch(["not a dict", {"action": "click_element", "ref": "e1"}])
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["validation_errors"])

    def test_batch_verify(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {
                    "action": "set_value",
                    "ref": ref,
                    "value": "x",
                    "verify": "value",
                    "expected": "fake-value",
                },
                {"action": "click_element", "ref": ref, "verify": "visible"},
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][0]["action_ok"])
        self.assertTrue(result["results"][0]["verification"]["passed"])
        self.assertTrue(result["results"][1]["verification"]["passed"])

    def test_batch_verify_failed(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {
                    "action": "set_value",
                    "ref": ref,
                    "value": "x",
                    "verify": "value",
                    "expected": "wrong",
                },
            ]
        )
        self.assertEqual(result["results"][0]["status"], "verification_failed")
        self.assertTrue(result["results"][0]["action_ok"])
        self.assertFalse(result["results"][0]["verification"]["passed"])

    def test_batch_verify_state(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        result = excel.batch(
            [
                {
                    "action": "toggle",
                    "ref": chk.element.ref,
                    "verify": "state",
                    "expected": "unchecked",
                },
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][0]["verification"]["passed"])

    def test_batch_unknown_verify_rejected(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch([{"action": "click_element", "ref": ref, "verify": "bogus"}])
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["validation_errors"])

    def test_batch_verify_missing_expected_rejected(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch([{"action": "click_element", "ref": ref, "verify": "value"}])
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["validation_errors"])

    def test_batch_unknown_ref(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch([{"action": "click_element", "ref": "nope"}])
        self.assertFalse(result["results"][0]["action_ok"])
        self.assertIn("unknown or its snapshot was pruned", result["results"][0]["error"])

    def test_batch_input_actions(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch(
            [
                {"action": "type_text", "text": "hello"},
                {"action": "keypress", "key": "enter"},
                {"action": "hotkey", "keys": ["ctrl", "s"]},
                {"action": "click", "x": 10, "y": 20},
                {"action": "double_click", "x": 10, "y": 20},
                {"action": "right_click", "x": 10, "y": 20},
                {"action": "scroll", "x": 0, "y": 0, "dy": -3},
                {"action": "drag", "start_x": 0, "start_y": 0, "end_x": 9, "end_y": 9},
            ]
        )
        self.assertEqual(result["status"], "success")
        calls = self.desktop.provider.calls
        self.assertIn(("type_text", "hello"), calls)
        self.assertIn(("press_key", "enter"), calls)
        self.assertIn(("hotkey", ("ctrl", "s")), calls)
        self.assertIn(("click", 10, 20, "left"), calls)
        self.assertIn(("double_click", 10, 20), calls)
        self.assertIn(("right_click", 10, 20), calls)
        self.assertIn(("scroll", 0, 0, 0, -3), calls)

    def test_batch_screenshot(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch([{"action": "screenshot"}])
        self.assertEqual(result["status"], "success")
        self.assertIn("image", result["results"][0])
        self.assertEqual(result["results"][0]["image"], "cG5n")

    def test_batch_observe(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch([{"action": "observe"}])
        self.assertEqual(result["status"], "success")
        self.assertIn("elements", result["results"][0])
        self.assertIn("snapshot_id", result["results"][0])

    def test_batch_wait_for_element(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch(
            [{"action": "wait_for_element", "role": "button", "name": "Save", "timeout": 2.0}]
        )
        self.assertEqual(result["status"], "success")
        self.assertIn("element", result["results"][0])

    def test_batch_wait_for_stable(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch([{"action": "wait_for_stable", "timeout": 1.0, "settle": 0.1}])
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][0]["stable"])

    def test_batch_verify_actions(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {"action": "verify_value", "ref": ref, "expected": "fake-value"},
                {"action": "verify_value", "ref": ref, "expected": "wrong"},
            ]
        )
        self.assertTrue(result["results"][0]["verified"])
        self.assertFalse(result["results"][1]["verified"])

    def test_batch_locator(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch(
            [
                {
                    "action": "click_element",
                    "locator": {"role": "edit", "automation_id": "15"},
                }
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertIn(("click_element", ("edit", "", "15")), self.desktop.provider.calls)

    def test_batch_step_ids(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {"id": "step1", "action": "set_value", "ref": ref, "value": "x"},
                {"id": "step2", "action": "get_value", "ref": ref},
            ]
        )
        self.assertEqual(result["results"][0]["id"], "step1")
        self.assertEqual(result["results"][1]["id"], "step2")

    def test_batch_wait_actions(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        ref = chk.element.ref
        result = excel.batch(
            [
                {"action": "wait_for_hidden", "ref": ref, "timeout": 0.2},
                {"action": "wait_for_enabled", "ref": ref, "timeout": 0.5},
                {"action": "wait_for_state", "ref": ref, "state": "unchecked", "timeout": 0.5},
                {"action": "wait_for_value", "ref": ref, "expected": "x", "timeout": 0.2},
                {"action": "wait_for_active", "timeout": 0.2},
            ],
            on_error="continue",
        )
        self.assertFalse(result["results"][0]["hidden"])
        self.assertTrue(result["results"][1]["enabled"])
        self.assertTrue(result["results"][2]["has_state"])
        self.assertFalse(result["results"][3]["value_matches"])
        self.assertFalse(result["results"][4]["active"])

    def test_batch_wait_for_state_change(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        result = excel.batch(
            [
                {
                    "action": "wait_for_state_change",
                    "ref": chk.element.ref,
                    "from_state": "unchecked",
                    "to_state": "checked",
                    "timeout": 0.2,
                }
            ]
        )
        self.assertFalse(result["results"][0]["transitioned"])

    def test_batch_verify_state_and_visible(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        save = excel.find(role="button", name="Save")
        result = excel.batch(
            [
                {"action": "verify_state", "ref": chk.element.ref, "state": "unchecked"},
                {"action": "verify_visible", "ref": save.element.ref},
            ]
        )
        self.assertTrue(result["results"][0]["verified"])
        self.assertTrue(result["results"][1]["verified"])

    def test_batch_invalid_on_error(self):
        notepad = self.desktop.connect("Notepad")
        with self.assertRaises(ValueError):
            notepad.batch([], on_error="bogus")

    def test_batch_verify_with_no_handle(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [{"action": "get_value", "ref": ref, "verify": "value", "expected": "fake-value"}]
        )
        self.assertTrue(result["results"][0]["verification"]["passed"])

    def test_batch_screenshot_rect(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch([{"action": "screenshot"}])
        self.assertIn("rect", result["results"][0])
        self.assertEqual(result["results"][0]["rect"]["width"], 800)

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
        # Window screenshot must capture the window's rect, not the whole screen.
        self.assertEqual(shot.rect, Rect(100, 100, 1000, 700))
        self.assertIn(("screenshot", Rect(100, 100, 1000, 700)), self.desktop.provider.calls)

    def test_desktop_screenshot_region(self):
        shot = self.desktop.screenshot(Rect(-50, 10, 200, 300))
        self.assertEqual(shot.rect, Rect(-50, 10, 200, 300))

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

    def test_wait_until_validates_args(self):
        excel = self.desktop.connect("Excel")
        with self.assertRaises(ValueError):
            excel.wait_until(lambda w: True, timeout=-1)
        with self.assertRaises(ValueError):
            excel.wait_until(lambda w: True, interval=0)
        with self.assertRaises(ValueError):
            excel.wait_until(lambda w: True, interval=-0.1)

    def test_wait_for_element_survives_transient_provider_error(self):
        excel = self.desktop.connect("Excel")
        provider = self.desktop.provider
        real_capture = provider.capture_tree
        state = {"n": 0}

        def flaky(window_id, **kw):
            state["n"] += 1
            if state["n"] == 1:
                from python_computer_use.providers.base import ProviderError

                raise ProviderError("transient UIA failure")
            return real_capture(window_id, **kw)

        provider.capture_tree = flaky
        try:
            handle = excel.wait_for_element(role="button", name="Save", timeout=2.0)
        finally:
            provider.capture_tree = real_capture
        self.assertEqual(handle.element.name, "Save")

    def test_wait_for_element_ambiguous_raises(self):
        excel = self.desktop.connect("Excel")
        with self.assertRaises(LookupError):
            excel.wait_for_element(role="button", timeout=0.5)

    def test_wait_for_hidden(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        # Still present -> times out.
        self.assertFalse(excel.wait_for_hidden(handle, timeout=0.2, interval=0.05))
        # Element disappears -> hidden.
        self.desktop.provider.tree["w2"] = [
            e for e in self.desktop.provider.tree["w2"] if e.name != "Save"
        ]
        self.assertTrue(excel.wait_for_hidden(handle, timeout=1.0, interval=0.05))

    def test_wait_for_enabled(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        self.desktop.provider.save_enabled = False
        self.assertFalse(excel.wait_for_enabled(handle, timeout=0.2, interval=0.05))
        self.desktop.provider.save_enabled = True
        self.assertTrue(excel.wait_for_enabled(handle, timeout=1.0, interval=0.05))

    def test_wait_for_state_change(self):
        import threading

        excel = self.desktop.connect("Excel")
        handle = excel.find(role="checkbox", name="Gridlines")
        # Already in target state without seeing from-state -> must not pass.
        self.desktop.provider.chk_states = ("checked",)
        self.assertFalse(
            excel.wait_for_state_change(handle, "unchecked", "checked", timeout=0.2, interval=0.05)
        )
        # from -> to transition passes.
        self.desktop.provider.chk_states = ("unchecked",)
        threading.Timer(
            0.1, lambda: setattr(self.desktop.provider, "chk_states", ("checked",))
        ).start()
        self.assertTrue(
            excel.wait_for_state_change(handle, "unchecked", "checked", timeout=1.0, interval=0.05)
        )

    def test_wait_for_stable(self):
        excel = self.desktop.connect("Excel")
        self.assertTrue(excel.wait_for_stable(timeout=1.0, interval=0.05, settle=0.1))
        with self.assertRaises(ValueError):
            excel.wait_for_stable(timeout=1.0, settle=0)

    def test_wait_for_active(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.w2_active = True
        self.assertTrue(excel.wait_for_active(timeout=1.0, interval=0.05))
        self.desktop.provider.w2_active = False
        self.assertFalse(excel.wait_for_active(timeout=0.2, interval=0.05))

    def test_wait_for_window(self):
        from python_computer_use.providers.base import WaitTimeout

        self.desktop.provider.windows["w3"] = WindowInfo(
            "w3", "Word", "winword.exe", Rect(0, 0, 100, 100), False, True
        )
        w = self.desktop.wait_for_window("word", timeout=1.0, interval=0.05)
        self.assertEqual(w.window_id, "w3")
        with self.assertRaises(WaitTimeout):
            self.desktop.wait_for_window("nope", timeout=0.2, interval=0.05)

    def test_wait_for_window_closed(self):
        # Window still open -> times out.
        self.assertFalse(self.desktop.wait_for_window_closed("w2", timeout=0.2, interval=0.05))
        # Window gone -> returns True.
        self.desktop.provider.window_gone = True
        self.assertTrue(self.desktop.wait_for_window_closed("w2", timeout=1.0, interval=0.05))

    def test_state_bounded_history(self):
        sm = StateManager(max_snapshots=3)
        for i in range(10):
            sm.new_snapshot(
                "w1", [Element("", "button", f"b{i}", "", True, Rect(0, 0, 1, 1), None, "w1")]
            )
        self.assertLessEqual(len(sm._snapshots), 3)
        # Evicted refs raise StaleRefError, not KeyError.
        with self.assertRaises(StaleRefError):
            sm.get_element("e1")

    def test_state_auto_expiry(self):
        sm = StateManager(max_age=300.0)
        snap = sm.new_snapshot(
            "w1", [Element("", "button", "b", "", True, Rect(0, 0, 1, 1), None, "w1")]
        )
        ref = snap.elements[0].ref
        snap.created_at -= 1000
        sm.new_snapshot("w1", [])  # triggers automatic expiry
        self.assertNotIn(snap.snapshot_id, sm._snapshots)
        with self.assertRaises(StaleRefError):
            sm.get_element(ref)

    def test_state_ref_index_o1(self):
        sm = StateManager()
        snap = sm.new_snapshot(
            "w1",
            [
                Element("", "button", f"b{i}", "", True, Rect(0, 0, 1, 1), None, "w1")
                for i in range(50)
            ],
        )
        last = snap.elements[-1]
        self.assertIs(sm.get_element(last.ref), last)
        # Unknown ref -> explicit stale error.
        with self.assertRaises(StaleRefError):
            sm.get_element("e9999")

    def test_state_manager_validates_limits(self):
        with self.assertRaises(ValueError):
            StateManager(max_snapshots=0)
        with self.assertRaises(ValueError):
            StateManager(max_age=0)

    def test_get_element_unknown(self):
        # P0 fix: a pruned/unknown ref is a stale ref, not a programming
        # error — callers expect StaleRefError to decide on re-observe.
        with self.assertRaises(StaleRefError):
            self.desktop.state.get_element("nope")
        with self.assertRaises(KeyError):
            self.desktop.state.get_snapshot("nope")

    def test_observe_reports_truncation(self):
        # P0 fix: a partial tree must be flagged, not presented as complete.
        excel = self.desktop.connect("Excel")
        result = excel.observe()
        self.assertFalse(result["truncated"])
        excel._provider.truncated = True
        result = excel.observe()
        self.assertTrue(result["truncated"])

    def test_resolve_carries_original_ref(self):
        # P0 fix: the resolved (live) element keeps the original ref so
        # downstream links (get_children parent_ref) stay valid.
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        resolved = excel._state.resolve(
            handle.element.ref, excel.window_id, lambda: excel._capture()
        )
        self.assertEqual(resolved.ref, handle.element.ref)
        self.assertNotEqual(resolved.ref, "")

    @unittest.skipUnless(sys.platform == "win32", "Windows-only")
    def test_locate_uses_runtime_id_and_fails_on_ambiguity(self):
        # P0-2: duplicate identities must not silently resolve to the first
        # match. RuntimeId disambiguates; without it, raise.
        from python_computer_use.providers.base import AmbiguousElementError
        from python_computer_use.providers.windows import WindowsProvider, _element_props

        class FakeNode:
            def __init__(self, name, aid, rid, ctype=50000):
                self.CurrentName = name
                self.CurrentAutomationId = aid
                self.CurrentRuntimeId = rid
                self.CurrentControlType = ctype
                self.CurrentIsEnabled = True
                self.CurrentIsOffscreen = False
                self.CurrentBoundingRectangle = type(
                    "R", (), {"left": 0, "top": 0, "right": 10, "bottom": 10}
                )()
                self.CurrentLabeledBy = None
                self.CurrentHelpText = ""
                self._children = []

            def GetCurrentPattern(self, _pid):
                return None

        class FakeWalker:
            def __init__(self, root):
                self._root = root

            def GetFirstChildElement(self, node):
                return node._children[0] if node._children else None

            def GetNextSiblingElement(self, node):
                parent = node._parent
                idx = parent._children.index(node)
                return parent._children[idx + 1] if idx + 1 < len(parent._children) else None

        def make_tree(rids):
            root = FakeNode("Root", "", (1, 2))
            for rid in rids:
                child = FakeNode("OK", "", rid)
                child._parent = root
                root._children.append(child)
            return root

        prov = WindowsProvider()
        mod = type("M", (), {})()
        uia = type("U", (), {"mod": mod, "walker": None, "cache": None})()
        prov._uia = uia

        el = Element(
            "e1",
            "button",
            "OK",
            "",
            True,
            Rect(0, 0, 10, 10),
            None,
            "w1",
            ("button", "OK", ""),
            runtime_id=(1, 2, 7),
        )

        # 1. RuntimeId match wins over the first duplicate.
        root = make_tree([(1, 2, 9), (1, 2, 7)])
        uia.walker = FakeWalker(root)
        node = prov._locate(root, el)
        self.assertEqual(node.CurrentRuntimeId, (1, 2, 7))

        # 2. No RuntimeId stored + two matches -> refuse to guess.
        el2 = Element(
            "e2",
            "button",
            "OK",
            "",
            True,
            Rect(0, 0, 10, 10),
            None,
            "w1",
            ("button", "OK", ""),
        )
        root = make_tree([(1, 2, 9), (1, 2, 7)])
        uia.walker = FakeWalker(root)
        with self.assertRaises(AmbiguousElementError):
            prov._locate(root, el2)

        # 3. Single match resolves even without RuntimeId.
        root = make_tree([(1, 2, 9)])
        uia.walker = FakeWalker(root)
        node = prov._locate(root, el2)
        self.assertEqual(node.CurrentRuntimeId, (1, 2, 9))

        # 4. _element_props extracts runtime_id.
        props = _element_props(root._children[0], mod)
        self.assertEqual(props["runtime_id"], (1, 2, 9))

        # 5. Hitting the search cap must say "may exist deeper", not
        # "no longer in tree" — the element's absence is not proven.
        import python_computer_use.providers.windows as winmod

        root = make_tree([(1, 2, 9)])
        uia.walker = FakeWalker(root)
        with (
            patch.object(winmod, "_LOCATE_MAX_ELEMENTS", 1),
            self.assertRaises(ElementNotFoundError) as ctx,
        ):
            prov._locate(root, el2)
        self.assertIn("search cap", str(ctx.exception))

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

    @unittest.skipUnless(sys.platform == "win32", "Windows-only")
    def test_walk_deadline_truncates_and_cached_path_reads_cache(self):
        from python_computer_use.providers.windows import _element_props, _walk

        rect = type("R", (), {"left": 0, "top": 0, "right": 10, "bottom": 10})()

        class Node:
            # Only Cached* exist: a live Current* read would AttributeError,
            # proving the cached path never round-trips.
            CachedControlType = 50000
            CachedName = "n"
            CachedAutomationId = "a"
            CachedIsEnabled = True
            CachedIsOffscreen = False
            CachedBoundingRectangle = rect
            CachedHelpText = ""

            def GetCachedPattern(self, _pid):
                return None

        props = _element_props(Node(), None, cached=True)
        assert props is not None
        self.assertEqual((props["role"], props["name"], props["aid"]), ("button", "n", "a"))

        class Walker:
            def GetFirstChildElement(self, node):
                return Node()

            def GetNextSiblingElement(self, node):
                return None

        class Uia:
            walker = Walker()
            cache = None

        truncated = [False]
        # Deadline already in the past: nothing is yielded, truncated is set.
        out = list(_walk(Uia(), Node(), 8, 500, True, truncated, True, deadline=-1.0))  # type: ignore[arg-type]
        self.assertEqual(out, [])
        self.assertTrue(truncated[0])


if __name__ == "__main__":
    unittest.main()
