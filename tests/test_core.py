from __future__ import annotations

import contextlib
import sys
import unittest
from unittest.mock import patch

from python_computer_use.core.desktop import (
    _TYPE_READBACK_RETRIES,
    Desktop,
)
from python_computer_use.core.locator import Locator
from python_computer_use.core.monitors import (
    input_axis,
    monitor_away_from,
    monitor_for,
    overlap_area,
    pack_point,
    placement,
)
from python_computer_use.core.state import StateManager
from python_computer_use.core.types import (
    Element,
    Monitor,
    Point,
    Rect,
    Screenshot,
    TreeCapture,
    WindowInfo,
)
from python_computer_use.providers.base import (
    DesktopProvider,
    ElementNotFoundError,
    OutcomeUnknownError,
    ProviderError,
    ProviderUnavailableError,
    StaleRefError,
    WindowNotFoundError,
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
                Element(
                    "x",
                    "edit",
                    "Title",
                    "edtTitle",
                    True,
                    Rect(10, 70, 300, 20),
                    None,
                    "w2",
                    ("edit", "Title", "edtTitle"),
                    patterns=("value",),
                ),
            ],
        }
        self.calls: list[tuple] = []
        # mouse delivery method of each raw mouse call, in call order
        self.mouse_methods: list[str] = []
        # when True, capture_tree returns offscreen elements regardless
        self.show_offscreen = False
        self.truncated = False
        self.save_enabled = True
        self.chk_states = None  # None -> fixture default; else used verbatim
        self.w2_active = False
        self.window_gone = False
        # Verification-test switches:
        # stored value-pattern values, keyed by element identity
        self.values: dict[tuple, str] = {}
        # when set, set_value stores this instead of the requested value
        self.set_value_override: str | None = None
        # when True, toggle/select/expand/collapse actually flip states
        self.mutate_states = False
        # when True, toggle removes the checkbox from the tree (element gone)
        self.drop_chk_on_toggle = False
        # when True, get_value raises ProviderError (readback failure)
        self.fail_get_value = False
        # when True, click_element raises OutcomeUnknownError (action may have run)
        self.fail_click_outcome_unknown = False
        # when True, type_text moves focus from w1 to w2
        self.switch_focus_on_type = False
        # number of capture_tree calls (for capture-reuse assertions)
        self.capture_count = 0
        # when True, capture_tree includes a button that "appears" late
        self.show_late_btn = False
        # screenshot options received by the provider, in call order
        self.screenshot_opts: list[dict] = []
        # activate_window call count + "focus lands after N activations"
        self.activate_calls = 0
        self.activate_succeeds_after: int | None = None
        # focused_control() fixture: None -> provider cannot report focus.
        self.focused: dict | None = None
        # click_element moves focus here instead of the clicked element.
        self.click_focus_override: dict | None = None
        # click_element moves focus to an inner child (rich-text editor).
        self.click_focus_descendant = False
        # focus_contains returns False (focus elsewhere, not None).
        self.focus_contains_false = False
        # click_element clears focus (focused_control returns None).
        self.click_clears_focus = False
        # when set, type_text appends this instead of the typed text
        # (simulates an input method mangling / dropping characters)
        self.type_mangle: str | None = None
        # when True, type_text moves keyboard focus to another control
        self.type_moves_focus = False
        # when True, the first focused_control() read after typing returns
        # the pre-typing value (simulates UIA CurrentValue lagging the
        # last keystroke); later reads see the updated value
        self.type_delayed_value = False
        # when True, focused_control() keeps returning the pre-typing value
        # forever (the UIA value never refreshes)
        self.type_stuck_value = False
        self._stale_focus: dict | None = None
        # focused_control() call count
        self.focused_reads = 0
        # kwargs each capture_tree call received, in call order
        self.capture_kwargs: list[dict] = []
        # multi-monitor fixture: None -> list_monitors() is unsupported
        self.monitors: list[Monitor] | None = None
        # window_id of the terminal hosting the engine, None -> undetectable
        self.terminal_window: str | None = None
        self.move_calls: list[tuple[str, Rect]] = []
        self.move_unsupported = False
        self.move_fails = False
        self.move_noop = False
        # restored (normal) rects per window; missing -> unsupported
        self.restored_rects: dict[str, Rect] | None = None

    @property
    def platform_name(self) -> str:
        return "fake"

    def list_windows(self):
        return list(self.windows.values())

    def get_active_window(self):
        if self.w2_active:
            return self.get_window_info("w2")
        for w in self.windows.values():
            if w.is_active:
                return w
        return None

    def get_window_info(self, window_id):
        if window_id not in self.windows:
            raise WindowNotFoundError(f"Window {window_id} not found or hidden")
        if self.window_gone and window_id == "w2":
            raise WindowNotFoundError(f"Window {window_id} not found or hidden")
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
        self.activate_calls += 1
        if (
            self.activate_succeeds_after is not None
            and self.activate_calls >= self.activate_succeeds_after
        ):
            self.w2_active = True

    def list_monitors(self):
        if self.monitors is None:
            raise NotImplementedError
        return list(self.monitors)

    def terminal_window_id(self):
        return self.terminal_window

    def restored_rect(self, window_id):
        if self.restored_rects is None:
            raise NotImplementedError
        if window_id not in self.restored_rects:
            raise ProviderError(f"GetWindowPlacement failed for {window_id}")
        return self.restored_rects[window_id]

    def move_window(self, window_id, rect, *, maximize=None):
        if self.move_unsupported:
            raise NotImplementedError
        self.move_calls.append((window_id, rect))
        if self.move_fails:
            raise ProviderError("SetWindowPos refused")
        if self.move_noop:
            return
        info = self.windows[window_id]
        self.windows[window_id] = WindowInfo(
            info.window_id, info.title, info.process_name, rect, info.is_active, info.is_visible
        )

    def capture_tree(self, window_id, **_kw):
        # return fresh copies so ref assignment doesn't mutate the fixture
        self.capture_count += 1
        self.capture_kwargs.append(dict(_kw))
        include_offscreen = _kw.get("include_offscreen", False) or self.show_offscreen
        copies = []
        for e in self.tree[window_id]:
            if e.offscreen and not include_offscreen:
                continue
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
                    # Like the real provider: value-pattern elements carry their current value.
                    value=self.values.get(e.identity, e.value)
                    if "value" in e.patterns
                    else e.value,
                    states=states,
                    help_text=e.help_text,
                    offscreen=e.offscreen,
                )
            )
        if self.show_late_btn:
            late = Element(
                "",
                "button",
                "Late",
                "lateBtn",
                True,
                Rect(10, 100, 60, 20),
                None,
                window_id,
                ("button", "Late", "lateBtn"),
            )
            late._parent = next(e for e in copies if e.role == "window")
            copies.append(late)
        # Mirror the real provider: link children to their parent object
        # before refs exist; StateManager resolves _parent in a second pass.
        for c in copies:
            if c.role != "window":
                c._parent = next(e for e in copies if e.role == "window")
        return TreeCapture(elements=copies, truncated=self.truncated)

    def click_element(self, element):
        self.calls.append(("click_element", element.identity))
        if self.fail_click_outcome_unknown:
            raise OutcomeUnknownError("click_element raised; it may have taken effect")
        if self.click_clears_focus:
            self.focused = None
        elif self.click_focus_override is not None:
            self.focused = dict(self.click_focus_override)
        elif "value" in element.patterns:
            focused = {
                "role": element.role,
                "name": element.name,
                "automation_id": element.automation_id,
            }
            if self.click_focus_descendant:
                # Focus lands on an inner child.
                focused["automation_id"] = element.automation_id + "child"
            focused["value"] = self.values.get(element.identity, "")
            self.focused = focused

    def focus_contains(self, element):
        if self.focus_contains_false:
            return False
        focused = self.focused
        if focused is None:
            return None
        if (
            focused.get("role") == element.role
            and focused.get("name") == element.name
            and focused.get("automation_id") == element.automation_id
        ):
            return True
        return (
            focused.get("role") == element.role
            and focused.get("name") == element.name
            and focused.get("automation_id") == element.automation_id + "child"
        )

    def set_value(self, element, value):
        self.calls.append(("set_value", element.identity, value))
        if "value" in element.patterns:
            self.values[element.identity] = (
                self.set_value_override if self.set_value_override is not None else value
            )

    def get_value(self, element):
        self.calls.append(("get_value", element.identity))
        if self.fail_get_value:
            raise ProviderError("boom")
        if "value" in element.patterns:
            return self.values.get(element.identity, "")
        return "fake-value"

    def toggle(self, element):
        self.calls.append(("toggle", element.identity))
        if self.drop_chk_on_toggle:
            self.tree["w2"] = [
                e for e in self.tree["w2"] if e.identity != ("checkbox", "Gridlines", "chkGrid")
            ]
        if self.mutate_states:
            self.chk_states = ("unchecked",) if "checked" in element.states else ("checked",)

    def select(self, element):
        self.calls.append(("select", element.identity))
        if self.mutate_states:
            self.chk_states = ("selected",)

    def expand(self, element):
        self.calls.append(("expand", element.identity))
        if self.mutate_states:
            self.chk_states = ("expanded",)

    def collapse(self, element):
        self.calls.append(("collapse", element.identity))
        if self.mutate_states:
            self.chk_states = ("collapsed",)

    def scroll_into_view(self, element):
        self.calls.append(("scroll_into_view", element.identity))
        for e in self.tree[element.window_id]:
            if e.identity == element.identity:
                e.offscreen = False

    def get_children(self, element, limit=None):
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
        ][:limit]

    def screenshot(self, region=None, *, max_width=0, image_format="png", quality=85):
        self.calls.append(("screenshot", region))
        self.screenshot_opts.append(
            {"max_width": max_width, "image_format": image_format, "quality": quality}
        )
        r = region or Rect(0, 0, 800, 600)
        mime = "image/jpeg" if image_format in ("jpeg", "jpg") else "image/png"
        scale = 1.0
        if max_width and r.width > max_width:
            scale = max_width / r.width
        return Screenshot(b"png", r, mime_type=mime, scale=scale)

    def click(self, x, y, *, button="left", method="input"):
        self.calls.append(("click", x, y, button))
        self.mouse_methods.append(method)

    def double_click(self, x, y, *, method="input"):
        self.calls.append(("double_click", x, y))
        self.mouse_methods.append(method)

    def right_click(self, x, y, *, method="input"):
        self.calls.append(("right_click", x, y))
        self.mouse_methods.append(method)

    def hotkey(self, *keys):
        self.calls.append(("hotkey", keys))

    def drag(self, start, end, *, button="left", method="input"):
        self.calls.append(("drag", start, end, button))
        self.mouse_methods.append(method)

    def type_text(self, text):
        self.calls.append(("type_text", text))
        if self.focused is not None and "value" in self.focused:
            if self.type_delayed_value or self.type_stuck_value:
                self._stale_focus = dict(self.focused)
            appended = self.type_mangle if self.type_mangle is not None else text
            self.focused = {**self.focused, "value": self.focused["value"] + appended}
        if self.type_moves_focus:
            # The keystrokes landed in the control that had focus BEFORE the
            # move; the new control starts empty.
            self.focused = {
                "role": "button",
                "name": "Send",
                "automation_id": "sendBtn",
                "value": "",
            }
        if self.switch_focus_on_type:
            for wid, active in (("w1", False), ("w2", True)):
                w = self.windows[wid]
                self.windows[wid] = WindowInfo(
                    w.window_id, w.title, w.process_name, w.rect, active, w.is_visible
                )
        return text

    def focused_control(self):
        self.focused_reads += 1
        if self._stale_focus is not None:
            stale = dict(self._stale_focus)
            if not self.type_stuck_value:
                self._stale_focus = None
            return stale
        return dict(self.focused) if self.focused is not None else None

    def press_key(self, key):
        self.calls.append(("press_key", key))

    def scroll(self, x, y, *, dx=0, dy=0, method="input"):
        self.calls.append(("scroll", x, y, dx, dy))
        self.mouse_methods.append(method)


class NoScrollProvider(FakeProvider):
    scroll_into_view = DesktopProvider.scroll_into_view


class BareMonitorProvider(FakeProvider):
    """Leaves the optional monitor capabilities at their provider defaults."""

    list_monitors = DesktopProvider.list_monitors
    move_window = DesktopProvider.move_window
    terminal_window_id = DesktopProvider.terminal_window_id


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
        self.assertEqual(result["element_count"], 5)
        names = [e["name"] for e in result["elements"]]
        self.assertIn("Save", names)
        refs = [e["ref"] for e in result["elements"]]
        self.assertEqual(len(set(refs)), 5)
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

    def _add_offscreen_button(self) -> None:
        self.desktop.provider.tree["w2"].append(
            Element(
                "x",
                "button",
                "Publish",
                "btnPublish",
                True,
                Rect(10, 2000, 60, 20),
                None,
                "w2",
                ("button", "Publish", "btnPublish"),
                offscreen=True,
            )
        )

    def test_wait_for_element_finds_offscreen_by_default(self):
        self._add_offscreen_button()
        excel = self.desktop.connect("Excel")
        handle = excel.wait_for_element(role="button", name="Publish", timeout=2.0)
        self.assertTrue(handle.element.offscreen)
        self.assertTrue(handle.element.to_dict()["offscreen"])

    def test_wait_for_element_can_require_on_screen(self):
        from python_computer_use.providers.base import WaitTimeout

        self._add_offscreen_button()
        excel = self.desktop.connect("Excel")
        with self.assertRaises(WaitTimeout):
            excel.wait_for_element(
                role="button", name="Publish", timeout=0.5, include_offscreen=False
            )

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

    # ── self-verification: activate ──────────────────────────────────

    def test_activate_reports_focus_verification(self):
        excel = self.desktop.connect("Excel")
        res = excel.activate(timeout=0.2)
        self.assertFalse(res["active"])
        self.assertEqual(res["window_id"], "w2")
        self.desktop.provider.w2_active = True
        self.assertTrue(excel.activate(timeout=0.2)["active"])

    def test_activate_retries_until_focus_lands(self):
        excel = self.desktop.connect("Excel")
        provider = self.desktop.provider
        provider.activate_succeeds_after = 2
        res = excel.activate(timeout=0.1, interval=0.01, attempts=3, stable_ms=0)
        self.assertTrue(res["active"])
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(provider.activate_calls, 2)
        self.assertEqual(res["foreground"]["window_id"], "w2")

    def test_activate_failure_reports_attempts_and_foreground(self):
        excel = self.desktop.connect("Excel")
        res = excel.activate(timeout=0.05, interval=0.01, attempts=2, stable_ms=0)
        self.assertFalse(res["active"])
        self.assertEqual(res["attempts"], 2)
        # w1 (Notepad) holds the focus in the fixture — the thief is named.
        self.assertEqual(res["foreground"], {"window_id": "w1", "title": "Notepad"})

    def test_activate_rejects_focus_stolen_during_settle(self):
        excel = self.desktop.connect("Excel")
        provider = self.desktop.provider
        provider.w2_active = True
        real = provider.get_window_info
        reads = {"n": 0}

        def flaky(window_id):
            info = real(window_id)
            reads["n"] += 1
            if window_id == "w2" and reads["n"] > 1:
                return WindowInfo(
                    info.window_id,
                    info.title,
                    info.process_name,
                    info.rect,
                    False,
                    info.is_visible,
                )
            return info

        provider.get_window_info = flaky
        res = excel.activate(timeout=0.05, interval=0.01, attempts=2, stable_ms=100)
        self.assertFalse(res["active"])
        self.assertEqual(res["attempts"], 2)

    def test_activate_validates_args(self):
        excel = self.desktop.connect("Excel")
        with self.assertRaises(ValueError):
            excel.activate(attempts=0)
        with self.assertRaises(ValueError):
            excel.activate(stable_ms=-1)
        with self.assertRaises(ValueError):
            excel.activate(timeout=-1)

    # ── multi-monitor: keep the terminal visible ─────────────────────

    def _two_monitors(self):
        provider = self.desktop.provider
        provider.monitors = [
            Monitor(Rect(0, 0, 1920, 1080), True, "left"),
            Monitor(Rect(1920, 0, 1920, 1080), False, "right"),
        ]
        return provider

    def test_activate_moves_window_off_the_terminal_monitor(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"  # Notepad lives on the primary monitor
        provider.activate_succeeds_after = 1
        excel = self.desktop.connect("Excel")  # Excel does too
        res = excel.activate(timeout=0.1, interval=0.01, stable_ms=0)
        self.assertTrue(res["active"])
        self.assertTrue(res["monitor"]["moved"])
        self.assertEqual(res["monitor"]["monitor"]["left"], 1920)
        self.assertFalse(res["monitor"]["monitor"]["is_primary"])
        self.assertEqual(provider.move_calls[0][0], "w2")
        self.assertGreaterEqual(provider.move_calls[0][1].left, 1920)

    def test_activate_leaves_window_already_on_a_free_monitor(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.windows["w2"] = WindowInfo(
            "w2", "Excel", "excel.exe", Rect(2020, 100, 1000, 700), False, True
        )
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertNotIn("monitor", res)
        self.assertEqual(provider.move_calls, [])

    def test_activate_without_monitor_support_does_not_move(self):
        provider = self.desktop.provider
        provider.terminal_window = "w1"
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertNotIn("monitor", res)
        self.assertEqual(provider.move_calls, [])

    def test_single_monitor_does_not_relocate(self):
        provider = self.desktop.provider
        provider.monitors = [Monitor(Rect(0, 0, 2560, 1600), True, "only")]
        provider.terminal_window = "w1"
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertNotIn("monitor", res)
        self.assertEqual(provider.move_calls, [])

    def test_undetectable_terminal_does_not_relocate(self):
        provider = self._two_monitors()
        provider.terminal_window = None
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertNotIn("monitor", res)
        self.assertEqual(provider.move_calls, [])

    def test_terminal_window_gone_does_not_relocate(self):
        provider = self._two_monitors()
        provider.terminal_window = "gone"
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertNotIn("monitor", res)
        self.assertEqual(provider.move_calls, [])

    def test_prefer_free_monitor_false_keeps_the_window_put(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        res = self.desktop.connect("Excel").activate(
            prefer_free_monitor=False, timeout=0.05, interval=0.01, stable_ms=0
        )
        self.assertNotIn("monitor", res)
        self.assertEqual(provider.move_calls, [])

    def test_refused_move_is_reported_but_activation_proceeds(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.move_fails = True
        provider.activate_succeeds_after = 1
        res = self.desktop.connect("Excel").activate(timeout=0.1, interval=0.01, stable_ms=0)
        self.assertTrue(res["active"])
        self.assertFalse(res["monitor"]["moved"])
        self.assertIn("SetWindowPos", res["monitor"]["detail"])
        self.assertEqual(len(provider.move_calls), 1)

    def test_move_that_does_not_land_is_retried_once(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.move_noop = True
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertFalse(res["monitor"]["moved"])
        self.assertIn("did not land", res["monitor"]["detail"])
        self.assertEqual(len(provider.move_calls), 2)

    def test_provider_without_move_capability_is_skipped(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.move_unsupported = True
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertNotIn("monitor", res)

    def test_relocation_also_runs_on_failed_activation(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertFalse(res["active"])
        self.assertTrue(res["monitor"]["moved"])

    def test_move_to_free_monitor_reports_missing_window_as_none(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        self.assertIsNone(self.desktop.move_to_free_monitor("gone"))
        self.assertEqual(provider.move_calls, [])

    def test_move_to_free_monitor_reports_gone_after_move(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        real = provider.get_window_info
        calls = {"n": 0}

        def vanish_after_move(window_id):
            if window_id == "w2" and provider.move_calls:
                calls["n"] += 1
                raise ElementNotFoundError("window closed mid-move")
            return real(window_id)

        provider.get_window_info = vanish_after_move
        result = self.desktop.move_to_free_monitor("w2")
        self.assertFalse(result["moved"])
        self.assertEqual(calls["n"], 1)

    def test_minimized_window_is_moved_with_its_restored_size(self):
        # Minimized windows sit at -32000,-32000 as 160x28.
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.windows["w2"] = WindowInfo(
            "w2", "Excel", "excel.exe", Rect(-32000, -32000, 160, 28), False, True
        )
        provider.restored_rects = {"w2": Rect(100, 100, 1000, 700)}
        result = self.desktop.move_to_free_monitor("w2")
        self.assertTrue(result["moved"])
        self.assertEqual(provider.move_calls, [("w2", Rect(2380, 190, 1000, 700))])

    def test_minimized_window_without_restored_rect_is_left_alone(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.windows["w2"] = WindowInfo(
            "w2", "Excel", "excel.exe", Rect(-32000, -32000, 160, 28), False, True
        )
        self.assertIsNone(self.desktop.move_to_free_monitor("w2"))
        self.assertEqual(provider.move_calls, [])

    def test_minimized_window_restoring_on_a_free_monitor_is_left_alone(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.windows["w2"] = WindowInfo(
            "w2", "Excel", "excel.exe", Rect(-32000, -32000, 160, 28), False, True
        )
        provider.restored_rects = {"w2": Rect(2000, 100, 1000, 700)}
        self.assertIsNone(self.desktop.move_to_free_monitor("w2"))
        self.assertEqual(provider.move_calls, [])

    def test_maximized_window_keeps_its_restored_size(self):
        # A maximized window's live rect is the monitor's.
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.windows["w2"] = WindowInfo(
            "w2", "Excel", "excel.exe", Rect(-8, -8, 1936, 1096), False, True
        )
        provider.restored_rects = {"w2": Rect(200, 150, 800, 500)}
        result = self.desktop.move_to_free_monitor("w2")
        self.assertTrue(result["moved"])
        self.assertEqual(provider.move_calls[0][1], Rect(2480, 290, 800, 500))

    def test_restored_rect_failure_falls_back_to_the_live_rect(self):
        provider = self._two_monitors()
        provider.terminal_window = "w1"
        provider.restored_rects = {}  # supported, but fails for w2
        result = self.desktop.move_to_free_monitor("w2")
        self.assertTrue(result["moved"])
        self.assertEqual(provider.move_calls[0][1].width, 1000)

    def test_optional_monitor_capabilities_default_to_unsupported(self):
        desktop = Desktop(BareMonitorProvider())
        self.assertEqual(desktop.list_monitors(), [])
        self.assertIsNone(desktop.terminal_rect())
        self.assertIsNone(desktop.move_to_free_monitor("w2"))
        res = desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertNotIn("monitor", res)

    def test_monitor_enumeration_failure_does_not_break_activation(self):
        # A provider-side failure (e.g. EnumDisplayMonitors failing) must be
        # swallowed: relocation is a convenience and never may turn the
        # always-succeeding legacy activation into a hard error.
        provider = self.desktop.provider
        provider.terminal_window = "w1"

        def broken():
            raise ProviderError("EnumDisplayMonitors failed")

        provider.list_monitors = broken
        self.assertEqual(self.desktop.list_monitors(), [])
        self.assertIsNone(self.desktop.move_to_free_monitor("w2"))
        res = self.desktop.connect("Excel").activate(timeout=0.05, interval=0.01, stable_ms=0)
        self.assertEqual(provider.activate_calls, 3)  # activation ran normally
        self.assertNotIn("monitor", res)

    # ── focus snapshot + focused control ────────────────────────────

    def test_focus_snapshot_without_focused_control(self):
        # Provider that cannot report a focused control: shape unchanged.
        self.assertEqual(self.desktop.focus_snapshot(), {"window_id": "w1", "title": "Notepad"})

    def test_focus_snapshot_reports_focused_control(self):
        self.desktop.provider.focused = {
            "role": "edit",
            "name": "Release description",
            "automation_id": "release_body",
            "value": "draft text",
        }
        snap = self.desktop.focus_snapshot()
        self.assertEqual(snap["focused"]["role"], "edit")
        self.assertEqual(snap["focused"]["automation_id"], "release_body")
        self.assertEqual(snap["focused"]["value"], "draft text")

    def test_focus_snapshot_truncates_long_value(self):
        long_value = "x" * 400
        self.desktop.provider.focused = {
            "role": "edit",
            "name": "Body",
            "automation_id": "body",
            "value": long_value,
        }
        preview = self.desktop.focus_snapshot()["focused"]["value"]
        self.assertLess(len(preview), len(long_value))
        self.assertIn("(400 chars)", preview)

    # ── type_text readback verification ─────────────────────────────

    def _focus_editor(self, value=""):
        self.desktop.provider.focused = {
            "role": "edit",
            "name": "Release description",
            "automation_id": "release_body",
            "value": value,
        }

    def test_type_text_readback_passes(self):
        self._focus_editor()
        res = self.desktop.type_text_with_readback("line one\n- item A")
        self.assertTrue(res["performed"])
        self.assertTrue(res["passed"])
        self.assertEqual(res["after"], "line one\n- item A")

    def test_type_text_readback_detects_missing_text(self):
        self._focus_editor()
        self.desktop.provider.type_mangle = "- item"
        res = self.desktop.type_text_with_readback("line one\n- item A")
        self.assertTrue(res["performed"])
        self.assertFalse(res["passed"])
        self.assertIn("missing", res["detail"].lower())

    def test_type_text_readback_detects_no_effect(self):
        self._focus_editor()
        self.desktop.provider.type_mangle = ""
        res = self.desktop.type_text_with_readback("hello")
        self.assertTrue(res["performed"])
        self.assertFalse(res["passed"])
        self.assertIn("unchanged", res["detail"])

    def test_type_text_readback_detects_focus_move(self):
        self._focus_editor()
        self.desktop.provider.type_moves_focus = True
        res = self.desktop.type_text_with_readback("hello")
        self.assertTrue(res["performed"])
        self.assertFalse(res["passed"])
        self.assertIn("focus moved", res["detail"])

    def test_type_text_readback_skipped_without_value_pattern(self):
        self.desktop.provider.focused = {"role": "button", "name": "Send", "automation_id": "s"}
        res = self.desktop.type_text_with_readback("hello")
        self.assertFalse(res["performed"])
        self.assertIn("no value pattern", res["detail"])

    def test_type_text_readback_skipped_without_focused_control(self):
        res = self.desktop.type_text_with_readback("hello")
        self.assertFalse(res["performed"])
        self.assertIn(("type_text", "hello"), self.desktop.provider.calls)

    def test_type_text_readback_retries_on_lagged_value(self):
        # UIA CurrentValue lags the last keystroke: the first readback sees
        # the pre-typing value, the retry sees the real one.
        self._focus_editor()
        self.desktop.provider.type_delayed_value = True
        res = self.desktop.type_text_with_readback("hello")
        self.assertTrue(res["performed"])
        self.assertTrue(res["passed"])
        self.assertEqual(res["after"], "hello")
        self.assertGreaterEqual(self.desktop.provider.focused_reads, 2)

    def test_type_text_readback_gives_up_after_retries(self):
        # The value never refreshes: all retries see the pre-typing value,
        # so the result is a genuine failure after the bounded retries.
        self._focus_editor()
        self.desktop.provider.type_stuck_value = True
        res = self.desktop.type_text_with_readback("hello")
        self.assertTrue(res["performed"])
        self.assertFalse(res["passed"])
        self.assertIn("unchanged", res["detail"])
        self.assertEqual(self.desktop.provider.focused_reads, 2 + _TYPE_READBACK_RETRIES)

    def test_type_text_readback_stops_retry_on_real_failure(self):
        # First readback sees the lagged value (unchanged), the retry sees
        # focus moved — a real failure must stop the retry loop immediately.
        self._focus_editor()
        self.desktop.provider.type_delayed_value = True
        self.desktop.provider.type_moves_focus = True
        res = self.desktop.type_text_with_readback("hello")
        self.assertFalse(res["passed"])
        self.assertIn("focus moved", res["detail"])
        self.assertEqual(self.desktop.provider.focused_reads, 3)

    def test_type_text_readback_no_retry_on_focus_move(self):
        # A real failure (focus moved) must not be retried: the value will
        # never contain the typed text, so retrying only wastes time.
        self._focus_editor()
        self.desktop.provider.type_moves_focus = True
        res = self.desktop.type_text_with_readback("hello")
        self.assertFalse(res["passed"])
        self.assertIn("focus moved", res["detail"])
        self.assertEqual(self.desktop.provider.focused_reads, 2)

    # ── list auto-continuation marker stripping ─────────────────────

    def test_strip_auto_list_marker_both_marked(self):
        from python_computer_use.core.desktop import strip_auto_list_marker

        self.assertEqual(strip_auto_list_marker("- item", "- "), "item")
        self.assertEqual(strip_auto_list_marker("1. next", "2. "), "next")
        self.assertEqual(strip_auto_list_marker("* b", "+ "), "b")

    def test_strip_auto_list_marker_editor_plain(self):
        from python_computer_use.core.desktop import strip_auto_list_marker

        self.assertEqual(strip_auto_list_marker("- item", ""), "- item")
        self.assertEqual(strip_auto_list_marker("plain", "- "), "plain")

    def test_strip_auto_list_marker_keeps_marker_after_existing_item(self):
        from python_computer_use.core.desktop import strip_auto_list_marker

        # Last line is earlier content, not a fresh auto-inserted marker.
        self.assertEqual(strip_auto_list_marker("- item", "- old item"), "- item")
        self.assertEqual(strip_auto_list_marker("2. b", "1. a"), "2. b")

    def test_settled_last_line_waits_for_the_enter(self):
        from python_computer_use.core.desktop import settled_last_line

        reads = iter([{"value": "- a"}, {"value": "- a"}, {"value": "- a\n- "}])
        self.assertEqual(settled_last_line(lambda: next(reads), "- a"), "- ")
        plain = iter([{"value": "x\r\n"}])  # plain editor: empty new line
        self.assertEqual(settled_last_line(lambda: next(plain), "x"), "")
        self.assertIsNone(settled_last_line(lambda: {"role": "edit"}, "- a"))
        stuck = settled_last_line(lambda: {"value": "- a"}, "- a")
        self.assertEqual(stuck, "- a")  # gives up; "- a" is not bare, so no strip
        calls = {"n": 0}

        def count():
            calls["n"] += 1
            return {"value": "- a"}

        settled_last_line(count, "- a", retries=0)
        self.assertEqual(calls["n"], 1)  # no waiting once the field is known to lag

    def test_strip_auto_list_marker_no_false_positives(self):
        from python_computer_use.core.desktop import strip_auto_list_marker

        # "-5" and "1.5x" are not list markers
        self.assertEqual(strip_auto_list_marker("-5", "- "), "-5")
        self.assertEqual(strip_auto_list_marker("1.5x", "1. "), "1.5x")

    # ── find budgets ────────────────────────────────────────────────

    def test_find_forwards_tree_budget(self):
        excel = self.desktop.connect("Excel")
        excel.find_all(role="button", max_depth=23, max_elements=1234)
        last = self.desktop.provider.capture_kwargs[-1]
        self.assertEqual(last["max_depth"], 23)
        self.assertEqual(last["max_elements"], 1234)
        excel.find(role="button", name="Save", max_depth=11, max_elements=222)
        last = self.desktop.provider.capture_kwargs[-1]
        self.assertEqual(last["max_depth"], 11)
        self.assertEqual(last["max_elements"], 222)

    def test_find_all_default_budget_matches_capture_defaults(self):
        excel = self.desktop.connect("Excel")
        excel.find_all(role="button")
        last = self.desktop.provider.capture_kwargs[-1]
        self.assertEqual(last["max_depth"], 8)
        self.assertEqual(last["max_elements"], 500)

    # ── self-verification: element actions ───────────────────────────

    def test_verified_toggle_fails_without_state_change(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="checkbox", name="Gridlines")
        res = excel.verified_element_action("toggle", handle)
        self.assertFalse(res["ok"])
        self.assertTrue(res["verification"]["performed"])
        self.assertFalse(res["verification"]["passed"])
        self.assertIn("unchanged", res["verification"]["detail"])

    def test_verified_toggle_passes_on_state_change(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.mutate_states = True
        handle = excel.find(role="checkbox", name="Gridlines")
        res = excel.verified_element_action("toggle", handle)
        self.assertTrue(res["ok"])
        self.assertTrue(res["verification"]["passed"])
        self.assertEqual(res["verification"]["after"], ["checked"])

    def test_verified_select_expand_collapse_pass_on_goal_state(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.mutate_states = True
        handle = excel.find(role="checkbox", name="Gridlines")
        for action, state in (
            ("select", "selected"),
            ("expand", "expanded"),
            ("collapse", "collapsed"),
        ):
            res = excel.verified_element_action(action, handle)
            self.assertTrue(res["ok"], action)
            self.assertTrue(res["verification"]["passed"], action)
            self.assertIn(state, res["verification"]["after"], action)

    def test_verified_select_unverifiable_without_state_reporting(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="checkbox", name="Gridlines")
        res = excel.verified_element_action("select", handle)
        self.assertFalse(res["verification"]["performed"])
        self.assertTrue(res["ok"])

    def test_verified_set_value_readback_pass_and_fail(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", name="Title")
        res = excel.verified_element_action("set_value", handle, value="hello")
        self.assertTrue(res["ok"])
        self.assertTrue(res["verification"]["performed"])
        self.assertTrue(res["verification"]["passed"])
        self.desktop.provider.set_value_override = "mangled"
        res = excel.verified_element_action("set_value", handle, value="hello")
        self.assertFalse(res["ok"])
        self.assertFalse(res["verification"]["passed"])
        self.assertIn("mangled", res["verification"]["detail"])

    def test_verified_set_value_skipped_without_value_pattern(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        res = excel.verified_element_action("set_value", handle, value="x")
        self.assertFalse(res["verification"]["performed"])
        self.assertTrue(res["ok"])

    def test_verified_click_reports_unverifiable(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        res = excel.verified_element_action("click_element", handle)
        self.assertTrue(res["ok"])
        self.assertFalse(res["verification"]["performed"])
        self.assertIn("cannot be verified", res["verification"]["detail"])

    def test_verified_click_editable_focus_lands(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", name="Title")
        res = excel.verified_element_action("click_element", handle)
        self.assertTrue(res["ok"])
        self.assertTrue(res["verification"]["performed"])
        self.assertTrue(res["verification"]["passed"])
        self.assertIn("focus is on the clicked field", res["verification"]["detail"])

    def test_verified_click_editable_focus_stays_away(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.click_focus_override = {
            "role": "edit",
            "name": "Other",
            "automation_id": "other",
            "value": "",
        }
        handle = excel.find(role="edit", name="Title")
        res = excel.verified_element_action("click_element", handle)
        self.assertFalse(res["ok"])
        self.assertTrue(res["verification"]["performed"])
        self.assertFalse(res["verification"]["passed"])
        self.assertIn("did NOT move", res["verification"]["detail"])
        self.assertIn("Other", res["verification"]["detail"])

    def test_verified_click_editable_focus_on_descendant(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.click_focus_descendant = True
        handle = excel.find(role="edit", name="Title")
        res = excel.verified_element_action("click_element", handle)
        self.assertTrue(res["ok"])
        self.assertTrue(res["verification"]["passed"])

    def test_verified_click_editable_focus_unavailable(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.focused = None
        self.desktop.provider.click_focus_override = None

        def no_focus(_element):
            return None

        self.desktop.provider.focus_contains = no_focus  # type: ignore[method-assign]
        handle = excel.find(role="edit", name="Title")
        res = excel.verified_element_action("click_element", handle)
        self.assertTrue(res["ok"])
        self.assertFalse(res["verification"]["performed"])
        self.assertIn("focus check unavailable", res["verification"]["detail"])

    def test_verify_focus(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", name="Title")
        self.assertFalse(excel.verify_focus(handle))
        excel.verified_element_action("click_element", handle)
        self.assertTrue(excel.verify_focus(handle))

    def test_verified_click_editable_focus_unsupported_provider(self):
        excel = self.desktop.connect("Excel")

        def unsupported(_element):
            raise NotImplementedError

        self.desktop.provider.focus_contains = unsupported  # type: ignore[method-assign]
        handle = excel.find(role="edit", name="Title")
        res = excel.verified_element_action("click_element", handle)
        self.assertTrue(res["ok"])
        self.assertFalse(res["verification"]["performed"])
        self.assertIn("focus check unavailable", res["verification"]["detail"])

    def test_verified_click_editable_focus_on_descendant_no_value(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.click_focus_override = {
            "role": "edit",
            "name": "Title",
            "automation_id": "edtTitlechild",
        }
        handle = excel.find(role="edit", name="Title")
        res = excel.verified_element_action("click_element", handle)
        self.assertTrue(res["ok"])
        self.assertTrue(res["verification"]["passed"])

    def test_verified_click_editable_focus_elsewhere_no_focused_control(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.click_clears_focus = True
        self.desktop.provider.focus_contains_false = True
        handle = excel.find(role="edit", name="Title")
        res = excel.verified_element_action("click_element", handle)
        self.assertFalse(res["ok"])
        self.assertIn("no focused control", res["verification"]["detail"])

    def test_verify_focus_unsupported_provider(self):
        excel = self.desktop.connect("Excel")

        def unsupported(_element):
            raise NotImplementedError

        self.desktop.provider.focus_contains = unsupported  # type: ignore[method-assign]
        handle = excel.find(role="edit", name="Title")
        self.assertFalse(excel.verify_focus(handle))

    def test_verify_element_effect_reports_gone_element(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        res = excel._verify_element_effect("toggle", chk, chk.element, None, None)
        self.assertFalse(res["performed"])
        self.assertFalse(res["passed"])
        self.assertIn("no longer present", res["detail"])
        self.assertIsNone(res["after"])

    def test_verified_element_action_validates_args(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", name="Title")
        with self.assertRaises(ValueError):
            excel.verified_element_action("set_value", handle)
        with self.assertRaises(ValueError):
            excel.verified_element_action("bogus", handle)

    def test_verified_action_when_element_goes_away(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="checkbox", name="Gridlines")
        self.desktop.provider.drop_chk_on_toggle = True
        res = excel.verified_element_action("toggle", handle)
        self.assertTrue(res["ok"])
        self.assertFalse(res["verification"]["performed"])
        self.assertIsNone(res["verification"]["after"])
        self.assertIn("no longer present", res["verification"]["detail"])

    def test_verified_toggle_unverifiable_without_state_reporting(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        res = excel.verified_element_action("toggle", handle)
        self.assertFalse(res["verification"]["performed"])
        self.assertTrue(res["ok"])

    def test_verified_set_value_readback_failure_reported(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", name="Title")
        self.desktop.provider.fail_get_value = True
        res = excel.verified_element_action("set_value", handle, value="hi")
        self.assertFalse(res["ok"])
        self.assertTrue(res["verification"]["performed"])
        self.assertFalse(res["verification"]["passed"])
        self.assertIn("readback failed", res["verification"]["detail"])

    # ── self-verification: batch wait steps ──────────────────────────

    def test_batch_wait_unmet_condition_fails_step(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch([{"action": "wait_for_active", "timeout": 0.2}])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed_steps"], 1)
        self.assertFalse(result["results"][0]["active"])
        self.assertIn("wait condition not met", result["results"][0]["error"])
        self.assertIn("active=false", result["results"][0]["error"])

    def test_batch_wait_met_condition_still_succeeds(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch([{"action": "wait_for_stable", "timeout": 1.0, "settle": 0.1}])
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][0]["stable"])

    # ── batch A: capture reuse ───────────────────────────────────────

    def test_batch_capture_reuse_single_walk(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        steps = [
            {"action": "set_value", "ref": ref, "value": "a"},
            {"action": "get_value", "ref": ref},
            {"action": "toggle", "ref": ref},
        ]
        before = self.desktop.provider.capture_count
        result = notepad.batch(steps)
        after = self.desktop.provider.capture_count
        self.assertEqual(result["status"], "success")
        self.assertEqual(after - before, 1)

    def test_batch_capture_reuse_disabled_walks_per_step(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        steps = [
            {"action": "set_value", "ref": ref, "value": "a"},
            {"action": "set_value", "ref": ref, "value": "b"},
            {"action": "set_value", "ref": ref, "value": "c"},
        ]
        before = self.desktop.provider.capture_count
        result = notepad.batch(steps, capture_reuse=False)
        after = self.desktop.provider.capture_count
        self.assertEqual(result["status"], "success")
        self.assertEqual(after - before, 3)

    # ── batch C: focus check + auto_verify ───────────────────────────

    def test_batch_input_fails_when_window_not_foreground(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch([{"action": "type_text", "text": "hi"}])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["results"][0]["action_ok"])
        self.assertIn("input would be delivered", result["results"][0]["error"])
        self.assertNotIn(("type_text", "hi"), self.desktop.provider.calls)

    def test_batch_input_reports_delivered_to_when_active(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch([{"action": "type_text", "text": "hi"}])
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["results"][0]["delivered_to"]["window_id"], "w1")

    def test_batch_steps_report_elapsed_ms(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch(
            [
                {"action": "type_text", "text": "hi"},
                {"action": "keypress", "key": "enter"},
            ]
        )
        self.assertEqual(result["status"], "success")
        for step_result in result["results"]:
            self.assertIsInstance(step_result["elapsed_ms"], float)
            self.assertGreaterEqual(step_result["elapsed_ms"], 0)

    def test_batch_skipped_steps_have_no_elapsed(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch(
            [
                {"action": "type_text", "text": "not foreground"},
                {"action": "type_text", "text": "never"},
            ],
            on_error="abort",
        )
        self.assertEqual(result["status"], "aborted")
        self.assertEqual(result["results"][1]["status"], "skipped")
        self.assertNotIn("elapsed_ms", result["results"][1])

    def test_batch_input_focus_check_opt_out(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch(
            [{"action": "type_text", "text": "hi"}],
            focus_policy="ignore",
        )
        self.assertEqual(result["status"], "success")
        # Not enforced, but still reported: the input went to Notepad.
        self.assertEqual(result["results"][0]["delivered_to"]["window_id"], "w1")
        self.assertIn(("type_text", "hi"), self.desktop.provider.calls)

    def test_batch_auto_verify_fails_without_state_change(self):
        excel = self.desktop.connect("Excel")
        chk = excel.find(role="checkbox", name="Gridlines")
        result = excel.batch(
            [{"action": "toggle", "ref": chk.element.ref}],
            auto_verify=True,
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"][0]["status"], "verification_failed")
        self.assertTrue(result["results"][0]["verification"]["performed"])
        self.assertFalse(result["results"][0]["verification"]["passed"])

    def test_batch_auto_verify_passes_on_state_change(self):
        excel = self.desktop.connect("Excel")
        self.desktop.provider.mutate_states = True
        chk = excel.find(role="checkbox", name="Gridlines")
        result = excel.batch(
            [{"action": "toggle", "ref": chk.element.ref}],
            auto_verify=True,
        )
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][0]["verification"]["passed"])

    def test_batch_auto_verify_set_value_readback(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", name="Title")
        result = excel.batch(
            [{"action": "set_value", "ref": handle.element.ref, "value": "hello"}],
            auto_verify=True,
        )
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][0]["verification"]["passed"])

    # ── batch B: dynamic refs ────────────────────────────────────────

    def test_batch_as_capture_and_dollar_ref(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        result = excel.batch(
            [
                {"action": "click_element", "ref": handle.element.ref, "as": "save"},
                {"action": "get_value", "ref": "$save"},
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["results"][0]["captured"], "save")
        self.assertEqual(result["results"][1]["value"], "fake-value")
        self.assertIn(("get_value", ("button", "Save", "FileSave")), self.desktop.provider.calls)

    def test_batch_dynamic_ref_from_mid_batch_element(self):
        import threading

        excel = self.desktop.connect("Excel")
        save = excel.find(role="button", name="Save")
        provider = self.desktop.provider
        steps = [
            {"action": "get_value", "ref": save.element.ref},
            {
                "action": "wait_for_element",
                "role": "button",
                "name": "Late",
                "timeout": 2.0,
                "as": "late",
            },
            {"action": "click_element", "ref": "$late"},
        ]
        timer = threading.Timer(0.2, lambda: setattr(provider, "show_late_btn", True))
        timer.start()
        try:
            result = excel.batch(steps)
        finally:
            timer.cancel()
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["results"][1]["captured"], "late")
        self.assertIn(("click_element", ("button", "Late", "lateBtn")), provider.calls)

    def test_batch_unknown_capture_name_fails_validation(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch([{"action": "click_element", "ref": "$nope"}])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"], [])
        self.assertIn("refers to no earlier step's 'as'", result["validation_errors"][0])

    def test_batch_capture_from_failed_step_fails_the_using_step(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch(
            [
                {"action": "wait_for_element", "name": "Nope", "timeout": 0, "as": "nope"},
                {"action": "click_element", "ref": "$nope"},
            ],
            on_error="continue",
        )
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["results"][1].get("action_ok"))
        self.assertIn("unknown capture '$nope'", result["results"][1]["error"])

    def test_batch_as_validation(self):
        excel = self.desktop.connect("Excel")
        save = excel.find(role="button", name="Save")
        result = excel.batch(
            [
                {"action": "click_element", "ref": save.element.ref, "as": "9bad"},
                {"action": "type_text", "text": "x", "as": "nope"},
            ]
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(result["validation_errors"]), 2)

    def test_batch_as_on_wait_for_element(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch(
            [
                {
                    "action": "wait_for_element",
                    "role": "button",
                    "name": "Save",
                    "timeout": 1.0,
                    "as": "save",
                },
                {"action": "verify_visible", "ref": "$save"},
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][1]["verified"])

    # ── batch D: snapshot pinning ────────────────────────────────────

    def test_state_pin_protects_from_eviction(self):
        sm = StateManager(max_snapshots=2)

        def el(name):
            return Element("", "button", name, "", True, Rect(0, 0, 1, 1), None, "w1")

        s1 = sm.new_snapshot("w1", [el("b1")])
        sm.pin(s1.snapshot_id)
        sm.new_snapshot("w1", [el("b2")])
        sm.new_snapshot("w1", [el("b3")])
        self.assertIn(s1.snapshot_id, sm._snapshots)
        self.assertIsNotNone(sm.get_element(s1.elements[0].ref))
        sm.unpin(s1.snapshot_id)
        sm.new_snapshot("w1", [el("b4")])
        self.assertNotIn(s1.snapshot_id, sm._snapshots)
        with self.assertRaises(StaleRefError):
            sm.get_element(s1.elements[0].ref)

    def test_state_pin_prevents_infinite_eviction_loop(self):
        sm = StateManager(max_snapshots=1)
        s1 = sm.new_snapshot("w1", [])
        sm.pin(s1.snapshot_id)
        sm.new_snapshot("w1", [])
        sm.new_snapshot("w1", [])
        self.assertEqual(len(sm._snapshots), 1)
        self.assertIn(s1.snapshot_id, sm._snapshots)

    def test_state_pin_protects_from_age_expiry(self):
        sm = StateManager(max_age=100.0)
        snap = sm.new_snapshot(
            "w1", [Element("", "button", "b", "", True, Rect(0, 0, 1, 1), None, "w1")]
        )
        ref = snap.elements[0].ref
        snap.created_at -= 1000
        sm.pin(snap.snapshot_id)
        sm.new_snapshot("w1", [])  # triggers _expire; pinned must survive
        self.assertIn(snap.snapshot_id, sm._snapshots)
        self.assertIsNotNone(sm.get_element(ref))
        sm.unpin(snap.snapshot_id)
        sm.new_snapshot("w1", [])
        self.assertNotIn(snap.snapshot_id, sm._snapshots)

    def test_snapshot_id_of(self):
        sm = StateManager()
        snap = sm.new_snapshot(
            "w1", [Element("", "button", "b", "", True, Rect(0, 0, 1, 1), None, "w1")]
        )
        self.assertEqual(sm.snapshot_id_of(snap.elements[0].ref), snap.snapshot_id)
        self.assertIsNone(sm.snapshot_id_of("e9999"))

    def test_batch_pins_entry_snapshot_across_evictions(self):
        desktop = Desktop(FakeProvider())
        desktop._state = StateManager(max_snapshots=2)
        excel = desktop.connect("Excel")
        save = excel.find(role="button", name="Save")
        steps = [
            {"action": "get_value", "ref": save.element.ref},
            {"action": "observe"},
            {"action": "observe"},
            {"action": "observe"},
            {"action": "get_value", "ref": save.element.ref},
        ]
        result = excel.batch(steps, capture_reuse=False)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["results"][4]["value"], "fake-value")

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
        self.assertEqual(len(result["results"]), 3)
        self.assertEqual(result["results"][2]["status"], "skipped")
        self.assertEqual(result["results"][2]["reason"], "previous_step_failed")

    def test_batch_has_side_effects_and_recovery_hint(self):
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
        self.assertIn("recovery_hint", result)
        self.assertIn("side effects", result["recovery_hint"])
        self.assertIn("do NOT blindly replay", result["recovery_hint"])
        self.assertTrue(result["results"][0]["has_side_effects"])
        self.assertFalse(result["results"][1]["has_side_effects"])
        self.assertFalse(result["results"][2]["has_side_effects"])

    def test_batch_no_recovery_hint_on_success(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch([{"action": "set_value", "ref": ref, "value": "ok"}])
        self.assertEqual(result["status"], "success")
        self.assertNotIn("recovery_hint", result)

    def test_batch_recovery_hint_verification_failed(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [{"action": "set_value", "ref": ref, "value": "x", "verify": "value", "expected": "y"}],
        )
        self.assertEqual(result["status"], "failed")
        hint = result["recovery_hint"]
        self.assertIn("failed verification", hint)
        self.assertIn("do not re-run it", hint)
        self.assertNotIn("safe to retry", hint)

    def test_batch_has_side_effects_on_read_only_actions(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {"action": "get_value", "ref": ref},
                {"action": "screenshot"},
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["results"][0]["has_side_effects"])
        self.assertFalse(result["results"][1]["has_side_effects"])

    def test_batch_outcome_unknown_counts_as_side_effect(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        self.desktop.provider.fail_click_outcome_unknown = True
        result = notepad.batch(
            [
                {"action": "click_element", "ref": ref},
                {"action": "get_value", "ref": ref},
            ]
        )
        self.assertEqual(result["status"], "failed")
        step = result["results"][0]
        self.assertEqual(step["error_code"], "outcome_unknown")
        self.assertFalse(step["action_ok"])
        # The action may have taken effect, so it must count as a side effect.
        self.assertTrue(step["has_side_effects"])
        hint = result["recovery_hint"]
        self.assertIn("step 0 failed (outcome_unknown): it may have taken effect", hint)
        self.assertIn("do NOT blindly replay", hint)
        # The failed step is uncertain, not completed.
        self.assertNotIn("completed and cannot be undone", hint)

    def test_batch_optional_outcome_unknown_still_warns(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        self.desktop.provider.fail_click_outcome_unknown = True
        result = notepad.batch([{"action": "click_element", "ref": ref, "optional": True}])
        # optional_failed does not fail the batch, but the unknown outcome must
        # still be reported: the click may have been delivered.
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["results"][0]["status"], "optional_failed")
        self.assertIn("recovery_hint", result)
        hint = result["recovery_hint"]
        self.assertIn("outcome is unknown", hint)
        self.assertIn("step(s) 0 may have taken effect", hint)
        self.assertNotIn("failure", hint)

    def test_batch_outcome_unknown_after_another_failure(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        self.desktop.provider.fail_click_outcome_unknown = True
        result = notepad.batch(
            [
                {"action": "get_value", "ref": "bad_ref"},
                {"action": "click_element", "ref": ref},
            ],
            on_error="continue",
        )
        self.assertEqual(result["status"], "failed")
        # The first failure is the stale ref, but the later click may have been
        # delivered: resuming from step 0 would replay it.
        self.assertIn("step 0 failed (stale_ref)", result["recovery_hint"])
        self.assertIn("step(s) 1 may have taken effect", result["recovery_hint"])

    def test_batch_timeout_hint_distinct_from_abort(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        result = notepad.batch(
            [
                {"action": "wait_for_stable", "timeout": 0.3, "settle": 0.25},
                {"action": "set_value", "ref": ref, "value": "x"},
            ],
            batch_timeout=0.1,
        )
        self.assertEqual(result["status"], "aborted")
        # A timeout is not a failure: nothing dangerous ran, so the hint must
        # not read like an on_error='abort' stop.
        self.assertIn("batch_timeout exceeded", result["recovery_hint"])
        self.assertNotIn("do NOT blindly replay", result["recovery_hint"])

    def test_batch_unknown_outcome_named_once_per_step(self):
        notepad = self.desktop.connect("Notepad")
        handle = notepad.find(role="edit", automation_id="15")
        ref = handle.element.ref
        self.desktop.provider.fail_click_outcome_unknown = True
        result = notepad.batch(
            [
                {"action": "get_value", "ref": "bad_ref"},
                {"action": "click_element", "ref": ref},
            ],
            on_error="continue",
        )
        hint = result["recovery_hint"]
        # The first failure is named once; the later unknown-outcome step is
        # named separately so it is not replayed.
        self.assertEqual(hint.count("step 0"), 1, hint)
        self.assertIn("step(s) 1 may have taken effect", hint)

    def test_batch_partial_input_counts_as_side_effect(self):
        notepad = self.desktop.connect("Notepad")
        provider = self.desktop.provider
        sent = provider.type_text

        def fail_after_first_line(text):
            sent(text.split("\n")[0])
            raise ProviderError("SendInput sent 3/6")

        provider.type_text = fail_after_first_line
        result = notepad.batch([{"action": "type_text", "text": "hi\nsend"}], focus_policy="ignore")
        step = result["results"][0]
        self.assertEqual(step["error_code"], "provider_error")
        self.assertTrue(step["has_side_effects"])
        self.assertNotIn("_input_sent", step)
        self.assertIn("may already have taken effect", result["recovery_hint"])
        self.assertIn("do NOT blindly replay", result["recovery_hint"])

    def test_batch_input_refused_before_sending_has_no_side_effect(self):
        notepad = self.desktop.connect("Notepad")
        self.desktop.provider.w2_active = True
        result = notepad.batch([{"action": "keypress", "key": "enter"}], focus_policy="require")
        step = result["results"][0]
        self.assertEqual(step["error_code"], "not_foreground")
        self.assertFalse(step["has_side_effects"])
        self.assertIn("failed (not_foreground) before its action was sent", result["recovery_hint"])
        self.assertNotIn("do NOT blindly replay", result["recovery_hint"])

    def test_batch_validation_failure_has_recovery_hint(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch([{"action": "unknown_action"}])
        self.assertEqual(result["status"], "failed")
        self.assertIn("no steps ran", result["recovery_hint"])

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

    def test_batch_rejects_non_string_action(self):
        excel = self.desktop.connect("Excel")
        errors = excel._validate_batch_steps([{"action": ["click"], "x": 1, "y": 1}])
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("step 0: unknown action ['click']", errors[0])

    def test_batch_validates_wait_for_element_locator(self):
        excel = self.desktop.connect("Excel")
        cases = {
            "no locator": {"action": "wait_for_element"},
            "empty locator": {"action": "wait_for_element", "locator": {}},
            "blank fields": {"action": "wait_for_element", "name": ""},
        }
        for label, step in cases.items():
            with self.subTest(label):
                errors = excel._validate_batch_steps([step])
                self.assertTrue(any("requires a 'locator'" in e for e in errors), errors)
        self.assertEqual(
            excel._validate_batch_steps([{"action": "wait_for_element", "name": "Save"}]), []
        )
        self.assertEqual(
            excel._validate_batch_steps(
                [{"action": "wait_for_element", "locator": {"role": "button"}}]
            ),
            [],
        )

    def test_batch_validates_locator_shape(self):
        excel = self.desktop.connect("Excel")
        provider = self.desktop.provider
        result = excel.batch(
            [
                {"action": "click_element", "locator": "Save"},
                {"action": "click_element", "locator": {}},
                {"action": "click_element", "locator": {"label": "Save"}},
            ],
            focus_policy="ignore",
        )
        self.assertEqual(result["completed_steps"], 0)
        errors = result["validation_errors"]
        self.assertTrue(any("step 0: 'locator' must be an object" in e for e in errors))
        self.assertTrue(any("step 1: 'locator' needs at least one" in e for e in errors))
        self.assertTrue(any("step 2: unknown locator key 'label'" in e for e in errors))
        self.assertNotIn("click_element", [c[0] for c in provider.calls])

    # ── batch auto-wait, optional steps, observe options ────────────

    def test_batch_waits_for_a_late_element(self):
        import threading

        excel = self.desktop.connect("Excel")
        provider = self.desktop.provider
        threading.Timer(0.3, lambda: setattr(provider, "show_late_btn", True)).start()
        result = excel.batch([{"action": "click_element", "locator": {"automation_id": "lateBtn"}}])
        step = result["results"][0]
        self.assertEqual(step["status"], "success", step)
        self.assertGreater(step["waited_ms"], 200)
        self.assertIn(("click_element", ("button", "Late", "lateBtn")), provider.calls)

    def test_batch_missing_element_fails_after_its_timeout(self):
        import time

        excel = self.desktop.connect("Excel")
        started = time.monotonic()
        result = excel.batch(
            [{"action": "click_element", "locator": {"name": "Nope"}, "timeout": 0.2}]
        )
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(result["results"][0]["error_code"], "not_found")
        no_wait = excel.batch(
            [{"action": "click_element", "locator": {"name": "Nope"}}], auto_wait=0
        )
        self.assertEqual(no_wait["status"], "failed")

    def test_batch_waits_for_enabled(self):
        import threading

        excel = self.desktop.connect("Excel")
        provider = self.desktop.provider
        provider.save_enabled = False
        ref = excel.find(role="button", name="Save").element.ref
        disabled = excel.batch([{"action": "click_element", "ref": ref, "timeout": 0.2}])
        self.assertEqual(disabled["results"][0]["error_code"], "disabled")
        self.assertNotIn(("click_element", ("button", "Save", "FileSave")), provider.calls)
        threading.Timer(0.2, lambda: setattr(provider, "save_enabled", True)).start()
        enabled = excel.batch([{"action": "click_element", "ref": ref}])
        self.assertEqual(enabled["status"], "success", enabled)
        # get_value does not need an enabled target.
        provider.save_enabled = False
        value = excel.batch([{"action": "get_value", "ref": ref, "timeout": 0}])
        self.assertEqual(value["status"], "success", value)

    def test_batch_without_capture_reuse_reads_enabled_live(self):
        # Snapshot says enabled; the control is disabled now: wait, don't click.
        provider = self.desktop.provider
        excel = self.desktop.connect("Excel")
        ref = excel.find(role="button", name="Save").element.ref

        def read_element(el):
            live = provider.capture_tree(el.window_id).elements
            return next(e for e in live if e.identity == el.identity)

        provider.read_element = read_element
        provider.save_enabled = False
        result = excel.batch(
            [{"action": "click_element", "ref": ref, "timeout": 0.2}], capture_reuse=False
        )
        self.assertEqual(result["results"][0]["error_code"], "disabled", result)
        self.assertNotIn(("click_element", ("button", "Save", "FileSave")), provider.calls)

    def test_batch_checks_report_actual(self):
        excel = self.desktop.connect("Excel")
        ref = excel.find(role="checkbox", name="Gridlines").element.ref
        result = excel.batch(
            [
                {"action": "verify_state", "ref": ref, "state": "checked"},
                {"action": "toggle", "ref": ref, "verify": "state", "expected": "indeterminate"},
            ],
            on_error="continue",
        )
        first, second = result["results"]
        self.assertEqual((first["verified"], first["actual"]), (False, ["unchecked"]))
        self.assertEqual(second["verification"]["actual"], ["unchecked"])
        self.assertEqual(second["status"], "verification_failed")

    def test_batch_auto_scrolls_offscreen_targets(self):
        excel, handle = self._offscreen_title()
        result = excel.batch([{"action": "click_element", "ref": handle.element.ref}])
        self.assertTrue(result["results"][0].get("auto_scrolled"), result)
        calls = [c[0] for c in self.desktop.provider.calls]
        self.assertLess(calls.index("scroll_into_view"), calls.index("click_element"))

    def test_batch_optional_step_does_not_stop_the_batch(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch(
            [
                {
                    "action": "click_element",
                    "locator": {"name": "Cookies"},
                    "optional": True,
                    "timeout": 0,
                },
                {"action": "click_element", "locator": {"name": "Save"}},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["failed_steps"], 0)
        self.assertEqual(result["results"][0]["status"], "optional_failed")
        self.assertEqual(result["results"][1]["status"], "success")
        bad = excel._validate_batch_steps(
            [{"action": "click_element", "locator": {"name": "x"}, "optional": "yes"}]
        )
        self.assertTrue(any("optional must be" in e for e in bad))

    def test_batch_slow_step_is_a_warning_not_a_failure(self):
        import time

        excel = self.desktop.connect("Excel")
        provider = self.desktop.provider
        real = provider.click_element

        def slow(el):
            time.sleep(0.15)
            real(el)

        provider.click_element = slow
        result = excel.batch(
            [
                {"action": "click_element", "locator": {"name": "Save"}},
                {"action": "click_element", "locator": {"name": "Undo"}},
            ],
            step_timeout=0.1,
        )
        self.assertEqual(result["status"], "success", result)
        self.assertIn("longer than step_timeout", result["results"][0]["warning"])
        self.assertEqual(len(result["results"]), 2)

    def test_batch_observe_options(self):
        excel = self.desktop.connect("Excel")
        result = excel.batch([{"action": "observe", "format": "outline", "interactive_only": True}])
        step = result["results"][0]
        self.assertNotIn("elements", step)
        self.assertIn('button "Save" [', step["outline"])
        self.assertIn("snapshot_id", step)
        bad = excel._validate_batch_steps([{"action": "observe", "format": "yaml"}])
        self.assertTrue(any("format must be" in e for e in bad))

    def test_wait_for_stable_survives_a_failing_first_read(self):
        excel = self.desktop.connect("Excel")
        provider = self.desktop.provider
        real, calls = provider.capture_tree, {"n": 0}

        def flaky(window_id, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ProviderError("COM hiccup")
            return real(window_id, **kw)

        provider.capture_tree = flaky
        self.assertTrue(excel.wait_for_stable(timeout=2, interval=0.02, settle=0.05))

    def test_wait_for_element_fails_fast_when_window_closes(self):
        import time

        excel = self.desktop.connect("Excel")
        self.desktop.provider.window_gone = True

        def gone(*_a, **_k):
            raise WindowNotFoundError("Window w2 was closed")

        self.desktop.provider.capture_tree = gone
        self.desktop.provider.find_elements = gone
        started = time.monotonic()
        with self.assertRaises(WindowNotFoundError):
            excel.wait_for_element(name="Save", timeout=5, interval=0.05)
        self.assertLess(time.monotonic() - started, 1)

    def test_wait_for_element_timeout_names_the_last_error(self):
        from python_computer_use.providers.base import WaitTimeout

        excel = self.desktop.connect("Excel")

        def broken(*_a, **_k):
            raise ProviderError("UIA RPC timeout")

        self.desktop.provider.capture_tree = broken
        self.desktop.provider.find_elements = broken
        with self.assertRaisesRegex(WaitTimeout, "last error: ProviderError: UIA RPC timeout"):
            excel.wait_for_element(name="Save", timeout=0.1, interval=0.02)

    # ── cancellation and error codes ────────────────────────────────

    def test_cancel_event_stops_waits_and_batches(self):
        import threading

        from python_computer_use.providers.base import OperationCancelled

        excel = self.desktop.connect("Excel")
        self.desktop.cancel_event = threading.Event()
        self.desktop.cancel_event.set()
        with self.assertRaises(OperationCancelled):
            excel.wait_for_active(timeout=5, interval=0.01)
        with self.assertRaises(OperationCancelled):
            excel.batch([{"action": "wait_for_active", "timeout": 5}], focus_policy="ignore")
        self.desktop.cancel_event = None
        self.assertFalse(excel.wait_for_active(timeout=0.02, interval=0.01))

    def test_error_codes(self):
        from python_computer_use.core.errors import describe, error_code
        from python_computer_use.providers.base import (
            AmbiguousElementError,
            OperationCancelled,
            SearchCapError,
            WaitTimeout,
        )

        cases = {
            "stale_ref": StaleRefError("x"),
            "ambiguous": AmbiguousElementError("x"),
            "search_cap": SearchCapError("x"),
            "not_found": ElementNotFoundError("x"),
            "unknown_window": WindowNotFoundError("x"),
            "timeout": WaitTimeout("x"),
            "cancelled": OperationCancelled("x"),
            "invalid_argument": ValueError("x"),
            "unsupported": NotImplementedError("x"),
            "provider_error": ProviderError("x"),
            "unavailable": ProviderUnavailableError("x"),
            "internal": RuntimeError("x"),
        }
        for code, exc in cases.items():
            self.assertEqual(error_code(exc), code, code)
        self.assertEqual(error_code(LookupError("Ambiguous locator: 2")), "ambiguous")
        self.assertEqual(error_code(LookupError("No element matching")), "not_found")
        self.assertEqual(describe(RuntimeError("boom")), "[internal] RuntimeError: boom")

    # ── mouse delivery method ───────────────────────────────────────

    def test_mouse_actions_default_to_real_input(self):
        d, provider = self.desktop, self.desktop.provider
        d.click(1, 2)
        d.double_click(1, 2)
        d.right_click(1, 2)
        d.scroll(1, 2, dy=1)
        d.drag(Point(1, 2), Point(3, 4))
        self.assertEqual(provider.mouse_methods, ["input"] * 5)

    def test_mouse_method_is_passed_through_and_validated(self):
        d, provider = self.desktop, self.desktop.provider
        d.click(1, 2, method="message")
        self.assertEqual(provider.mouse_methods, ["message"])
        with self.assertRaises(ValueError):
            d.click(1, 2, method="post")
        self.assertEqual(len(provider.mouse_methods), 1)

    def test_batch_mouse_method(self):
        notepad = self.desktop.connect("Notepad")
        provider = self.desktop.provider
        result = notepad.batch(
            [
                {"action": "click", "x": 1, "y": 2, "method": "message"},
                {"action": "drag", "start_x": 1, "start_y": 2, "end_x": 3, "end_y": 4},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(provider.mouse_methods, ["message", "input"])
        bad = notepad.batch([{"action": "click", "x": 1, "y": 2, "method": "post"}])
        self.assertTrue(any("method must be one of" in e for e in bad["validation_errors"]))
        self.assertIn(
            "unknown key 'method'",
            " ".join(
                notepad._validate_batch_steps(
                    [{"action": "type_text", "text": "a", "method": "input"}]
                )
            ),
        )

    # ── scroll into view ────────────────────────────────────────────

    def _offscreen_title(self):
        provider = self.desktop.provider
        provider.show_offscreen = True
        for e in provider.tree["w2"]:
            if e.identity == ("edit", "Title", "edtTitle"):
                e.offscreen = True
        excel = self.desktop.connect("Excel")
        return excel, excel.find(role="edit", automation_id="edtTitle")

    def test_scroll_into_view_is_verified(self):
        excel, handle = self._offscreen_title()
        self.assertTrue(handle.element.offscreen)
        result = excel.verified_element_action("scroll_into_view", handle)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["verification"]["performed"])
        self.assertIn(
            ("scroll_into_view", ("edit", "Title", "edtTitle")), self.desktop.provider.calls
        )

    def test_scroll_into_view_reports_still_offscreen(self):
        excel, handle = self._offscreen_title()
        self.desktop.provider.scroll_into_view = lambda el: None  # no effect
        result = excel.verified_element_action("scroll_into_view", handle)
        self.assertFalse(result["ok"])
        self.assertIn("still offscreen", result["verification"]["detail"])

    def test_batch_scroll_into_view(self):
        excel, handle = self._offscreen_title()
        result = excel.batch(
            [{"action": "scroll_into_view", "ref": handle.element.ref, "verify": "visible"}]
        )
        self.assertEqual(result["status"], "success", result)

    def test_offscreen_ref_resolves_without_read_element(self):
        # Fallback walks skip offscreen elements unless the ref itself was offscreen.
        provider = self.desktop.provider
        for e in provider.tree["w2"]:
            if e.identity == ("edit", "Title", "edtTitle"):
                e.offscreen = True
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", automation_id="edtTitle", include_offscreen=True)
        self.assertFalse(excel.verify_visible(handle))
        result = excel.verified_element_action("scroll_into_view", handle)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["verification"]["performed"])
        batch = excel.batch(
            [{"action": "scroll_into_view", "ref": handle.element.ref, "verify": "visible"}]
        )
        self.assertEqual(batch["status"], "success", batch)

    def test_onscreen_ref_walk_still_skips_offscreen(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="button", name="Save")
        self.desktop.provider.capture_kwargs.clear()
        excel.verify_visible(handle)
        self.assertFalse(self.desktop.provider.capture_kwargs[0]["include_offscreen"])

    def test_scroll_into_view_unsupported_is_a_provider_error(self):
        desktop = Desktop(NoScrollProvider())
        handle = desktop.connect("Excel").find(role="edit", automation_id="edtTitle")
        with self.assertRaisesRegex(ProviderError, "cannot scroll elements into view"):
            handle.scroll_into_view()

    # ── outline view ────────────────────────────────────────────────

    def test_observe_outline(self):
        excel = self.desktop.connect("Excel")
        obs = excel.observe(format="outline")
        self.assertNotIn("elements", obs)
        lines = obs["outline"].split("\n")
        self.assertRegex(lines[0], r'^window "Excel" \[e\d+\]$')
        self.assertTrue(lines[1].startswith('  button "Save" ['))
        self.assertIn("aid=FileSave", lines[1])
        self.assertTrue(any(line.endswith("aid=chkGrid unchecked") for line in lines))
        self.assertEqual(obs["element_count"], 5)

    def test_observe_interactive_only_registers_every_element(self):
        provider = self.desktop.provider
        provider.tree["w2"].append(
            Element(
                "x", "text", "Label", "", True, Rect(0, 0, 9, 9), None, "w2", ("text", "Label", "")
            )
        )
        excel = self.desktop.connect("Excel")
        obs = excel.observe(interactive_only=True)
        roles = [e["role"] for e in obs["elements"]]
        self.assertNotIn("text", roles)
        self.assertEqual(roles[0], "window")
        self.assertEqual(obs["element_count"], len(roles))
        snap = self.desktop.state.get_snapshot(obs["snapshot_id"])
        self.assertIn("text", [e.role for e in snap.elements])

    def test_observe_rejects_unknown_format(self):
        with self.assertRaises(ValueError):
            self.desktop.connect("Excel").observe(format="yaml")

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

    def test_batch_wait_for_element_offscreen(self):
        self._add_offscreen_button()
        excel = self.desktop.connect("Excel")
        result = excel.batch(
            [
                {
                    "action": "wait_for_element",
                    "role": "button",
                    "name": "Publish",
                    "timeout": 2.0,
                }
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][0]["element"]["offscreen"])

    def test_batch_wait_for_element_rejects_offscreen(self):
        self._add_offscreen_button()
        excel = self.desktop.connect("Excel")
        result = excel.batch(
            [
                {
                    "action": "wait_for_element",
                    "role": "button",
                    "name": "Publish",
                    "timeout": 0.5,
                    "include_offscreen": False,
                }
            ],
            on_error="continue",
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("not found within", result["results"][0].get("error", ""))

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

    def test_batch_click_verify_focus(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", name="Title")
        ref = handle.element.ref
        result = excel.batch(
            [
                {"action": "click_element", "ref": ref, "verify": "focus"},
                {"action": "click_element", "ref": ref, "verify": "focus"},
            ]
        )
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["results"][0]["verification"]["passed"])
        self.assertTrue(result["results"][1]["verification"]["passed"])
        self.desktop.provider.click_focus_override = {
            "role": "edit",
            "name": "Other",
            "automation_id": "other",
            "value": "",
        }
        result = excel.batch([{"action": "click_element", "ref": ref, "verify": "focus"}])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"][0]["status"], "verification_failed")
        self.assertFalse(result["results"][0]["verification"]["passed"])

    def test_batch_verify_focus_rejected_for_non_click(self):
        excel = self.desktop.connect("Excel")
        handle = excel.find(role="edit", name="Title")
        result = excel.batch(
            [{"action": "set_value", "ref": handle.element.ref, "value": "x", "verify": "focus"}]
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("only supported for click_element", result["validation_errors"][0])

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

    def test_batch_screenshot_image_options(self):
        notepad = self.desktop.connect("Notepad")
        result = notepad.batch(
            [{"action": "screenshot", "max_width": 400, "image_format": "jpeg", "quality": 60}]
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["results"][0]["mime_type"], "image/jpeg")
        self.assertAlmostEqual(result["results"][0]["scale"], 0.5)
        self.assertEqual(
            self.desktop.provider.screenshot_opts[-1],
            {"max_width": 400, "image_format": "jpeg", "quality": 60},
        )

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

    def test_screenshot_forwards_image_options(self):
        excel = self.desktop.connect("Excel")
        shot = excel.screenshot(max_width=500, image_format="jpeg", quality=70)
        self.assertEqual(
            self.desktop.provider.screenshot_opts[-1],
            {"max_width": 500, "image_format": "jpeg", "quality": 70},
        )
        # Downscaled image reports scale + source rect; coords stay in source space.
        self.assertEqual(shot.mime_type, "image/jpeg")
        self.assertAlmostEqual(shot.scale, 0.5)
        self.assertEqual(shot.image_width, 500)
        self.assertEqual(shot.rect, Rect(100, 100, 1000, 700))

    def test_desktop_screenshot_forwards_image_options(self):
        shot = self.desktop.screenshot(Rect(0, 0, 400, 200), max_width=200)
        self.assertAlmostEqual(shot.scale, 0.5)
        self.assertEqual(shot.image_width, 200)
        self.assertEqual(shot.image_height, 100)
        self.assertEqual(shot.rect, Rect(0, 0, 400, 200))
        self.assertEqual(self.desktop.provider.screenshot_opts[-1]["max_width"], 200)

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

    def test_wait_for_window_closed_ignores_transient_read_errors(self):
        from python_computer_use.providers.base import ProviderError

        provider = self.desktop.provider
        real = provider.get_window_info
        calls = {"n": 0}

        def flaky(window_id):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ProviderError("window w2 is not responding")
            return real(window_id)

        # A failed read is not proof of closing: the open window times out.
        with patch.object(provider, "get_window_info", flaky):
            self.assertFalse(self.desktop.wait_for_window_closed("w2", timeout=0.2, interval=0.05))
        self.assertGreater(calls["n"], 1, "polling must continue after the error")

        # A read that keeps failing never reports the window closed either.
        with patch.object(provider, "get_window_info", side_effect=ProviderError("not responding")):
            self.assertFalse(self.desktop.wait_for_window_closed("w2", timeout=0.1, interval=0.05))

        # A failed read followed by a real close is still detected.
        calls["n"] = 0
        provider.window_gone = True
        with patch.object(provider, "get_window_info", flaky):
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
        from python_computer_use.providers.windows import WindowsProvider
        from python_computer_use.providers.windows._uia import _element_props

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

            def GetRuntimeId(self):
                return self.CurrentRuntimeId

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
        uia = type(
            "U",
            (),
            {
                "mod": mod,
                "walker": None,
                "cache": None,
                "probe": None,
                "rid_probe": None,
                "focus": None,
                "parent_probe": None,
            },
        )()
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
        import python_computer_use.providers.windows.provider as winmod

        root = make_tree([(1, 2, 9)])
        uia.walker = FakeWalker(root)
        with (
            patch.object(winmod, "_LOCATE_MAX_ELEMENTS", 1),
            self.assertRaises(ElementNotFoundError) as ctx,
        ):
            prov._locate(root, el2)
        self.assertIn("search cap", str(ctx.exception))

    @unittest.skipUnless(sys.platform == "win32", "Windows-only")
    def test_node_cache_hit_and_invalidation(self):
        import python_computer_use.providers._common as common
        from python_computer_use.providers.windows import WindowsProvider

        class CNode:
            def __init__(self, rid, dead=False):
                self.CurrentRuntimeId = rid
                self.CurrentControlType = 50000
                self.CurrentName = "OK"
                self.CurrentAutomationId = ""
                self.CurrentIsEnabled = True
                self.CurrentIsOffscreen = False
                self.CurrentBoundingRectangle = type(
                    "R", (), {"left": 0, "top": 0, "right": 10, "bottom": 10}
                )()
                self.CurrentLabeledBy = None
                self.CurrentHelpText = ""
                self._dead = dead
                self._children = []

            def GetRuntimeId(self):
                if self._dead:
                    raise RuntimeError("NULL COM pointer access")
                return self.CurrentRuntimeId

            def GetCurrentPattern(self, _pid):
                return None

        class CWalker:
            def __init__(self, root):
                self._root = root

            def GetFirstChildElement(self, node):
                return node._children[0] if node._children else None

            def GetNextSiblingElement(self, node):
                return None

        prov = WindowsProvider()
        prov._uia = type(
            "U",
            (),
            {
                "mod": type("M", (), {})(),
                "walker": None,
                "cache": None,
                "probe": None,
                "rid_probe": None,
                "focus": None,
                "parent_probe": None,
            },
        )()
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

        # 1. Live cached node is returned without touching the walker.
        live = CNode((1, 2, 7))
        prov._node_cache[("w1", (1, 2, 7))] = live
        prov._uia.walker = None
        self.assertIs(prov._locate(None, el), live)

        # 2. Dead cached node is evicted; walk finds the live control and caches it.
        dead = CNode((1, 2, 7), dead=True)
        prov._node_cache[("w1", (1, 2, 7))] = dead
        root = CNode((1, 2))
        child = CNode((1, 2, 7))
        child._parent = root
        root._children.append(child)
        prov._uia.walker = CWalker(root)
        self.assertIs(prov._locate(root, el), child)
        self.assertIs(prov._node_cache[("w1", (1, 2, 7))], child)

        # 2b. Same RuntimeId in another window is a different cache entry.
        other = CNode((1, 2, 7))
        prov._node_cache[("w2", (1, 2, 7))] = other
        el2 = Element(
            "e2",
            "button",
            "OK",
            "",
            True,
            Rect(0, 0, 10, 10),
            None,
            "w2",
            ("button", "OK", ""),
            runtime_id=(1, 2, 7),
        )
        self.assertIs(prov._locate(None, el2), other)
        self.assertIs(prov._node_cache[("w1", (1, 2, 7))], child)

        # 2c. Same RuntimeId but a renamed control is not the element: evicted.
        renamed = CNode((1, 2, 7))
        renamed.CurrentName = "Cancel"
        prov._node_cache[("w1", (1, 2, 7))] = renamed
        self.assertIs(prov._locate(root, el), child)
        self.assertIs(prov._node_cache[("w1", (1, 2, 7))], child)

        # 2d. A labeled edit: raw UIA name is empty, stored name came from LabeledBy.
        field = CNode((1, 2, 9))
        field.CurrentControlType, field.CurrentName = 50004, ""
        prov._node_cache[("w1", (1, 2, 9))] = field
        labeled = Element(
            "e3",
            "edit",
            "File name",
            "",
            True,
            Rect(0, 0, 10, 10),
            None,
            "w1",
            ("edit", "File name", ""),
            runtime_id=(1, 2, 9),
        )
        self.assertIs(prov._locate(None, labeled), field)

        # 2e. A control that left the screen (empty rect) is not reused.
        hidden = CNode((1, 2, 7))
        hidden.CurrentBoundingRectangle = type(
            "R", (), {"left": 0, "top": 0, "right": 0, "bottom": 0}
        )()
        prov._node_cache[("w1", (1, 2, 7))] = hidden
        self.assertIs(prov._locate(root, el), child)

        # 2f. Actions also need the node under the window root; reads don't.
        class PWalker(CWalker):
            def GetParentElement(self, node):
                return getattr(node, "_parent", None)

        detached = CNode((1, 2, 7))  # answers reads but has no parent chain
        prov._uia.walker = PWalker(root)
        prov._node_cache[("w1", (1, 2, 7))] = detached
        self.assertIs(prov._locate(root, el), detached)
        self.assertIs(prov._locate(root, el, for_action=True), child)
        self.assertIs(prov._node_cache[("w1", (1, 2, 7))], child)
        self.assertIs(prov._locate(root, el, for_action=True), child)  # attached: hit

        # 2g. With a UIA cache request: one BuildUpdatedCache read, cached parent walk.
        class Cached:
            def __init__(self, live):
                self._live = live
                for attr in ("ControlType", "Name", "AutomationId", "BoundingRectangle"):
                    setattr(self, "Cached" + attr, getattr(live, "Current" + attr))

            def GetCachedPropertyValue(self, _pid):
                return self._live.GetRuntimeId()

        class CachedNode(CNode):
            def BuildUpdatedCache(self, _cr):
                return Cached(self)

        class CachedWalker(PWalker):
            def GetParentElementBuildCache(self, node, _cr):
                parent = getattr(getattr(node, "_live", node), "_parent", None)
                return Cached(parent) if parent is not None else None

        croot = CachedNode((1, 2))
        cbutton = CachedNode((1, 2, 7))
        cbutton._parent = croot
        prov._uia.probe = prov._uia.rid_probe = object()
        prov._uia.walker = CachedWalker(croot)
        prov._node_cache[("w1", (1, 2, 7))] = cbutton
        self.assertIs(prov._locate(croot, el, for_action=True), cbutton)
        prov._uia.probe = prov._uia.rid_probe = None

        # 3. Cache is bounded: oldest entries evict first.
        with patch.object(common, "NODE_CACHE_MAX", 2):
            prov._node_cache.clear()
            prov._cache_node(
                CNode((1, 2, 1)),
                Element(
                    "a",
                    "button",
                    "A",
                    "",
                    True,
                    Rect(0, 0, 1, 1),
                    None,
                    "w1",
                    ("button", "A", ""),
                    runtime_id=(1, 2, 1),
                ),
            )
            prov._cache_node(
                CNode((1, 2, 2)),
                Element(
                    "b",
                    "button",
                    "B",
                    "",
                    True,
                    Rect(0, 0, 1, 1),
                    None,
                    "w1",
                    ("button", "B", ""),
                    runtime_id=(1, 2, 2),
                ),
            )
            prov._cache_node(
                CNode((1, 2, 3)),
                Element(
                    "c",
                    "button",
                    "C",
                    "",
                    True,
                    Rect(0, 0, 1, 1),
                    None,
                    "w1",
                    ("button", "C", ""),
                    runtime_id=(1, 2, 3),
                ),
            )
        self.assertEqual(set(prov._node_cache), {("w1", (1, 2, 2)), ("w1", (1, 2, 3))})

    @unittest.skipUnless(sys.platform == "win32", "Windows-only")
    def test_window_ids_do_not_follow_a_reused_hwnd(self):
        import python_computer_use.providers.windows.provider as winmod
        from python_computer_use.providers.windows import WindowsProvider

        prov = WindowsProvider()
        pids = {100: 1}
        alive = {100}
        with (
            patch.object(winmod, "_window_pid", lambda h: pids[h]),
            patch.object(winmod.user32, "IsWindow", lambda h: h in alive),
        ):
            wid = prov._register_hwnd(100)
            self.assertEqual(prov._register_hwnd(100), wid)  # same window: same id
            self.assertEqual(prov._hwnd(wid), 100)
            prov._node_cache[(wid, (1,))] = object()
            pids[100] = 2  # window closed, HWND reused by another process
            with self.assertRaises(WindowNotFoundError):
                prov._hwnd(wid)
            self.assertNotIn((wid, (1,)), prov._node_cache)
            new = prov._register_hwnd(100)
            self.assertNotEqual(new, wid)
            alive.clear()  # closed for good
            with self.assertRaises(WindowNotFoundError):
                prov._hwnd(new)
            self.assertEqual(prov._hwnds, {})

    @unittest.skipUnless(sys.platform == "win32", "Windows-only")
    def test_typelib_copy_refreshes_when_stale(self):
        import os
        import tempfile
        from pathlib import Path

        from python_computer_use.providers.windows._uia import _stale_copy

        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "src.dll"), os.path.join(d, "dst.dll")
            Path(src).write_bytes(b"v1")
            self.assertTrue(_stale_copy(src, dst))  # missing
            Path(dst).write_bytes(b"v1")
            os.utime(dst, (os.stat(src).st_atime, os.stat(src).st_mtime))
            self.assertFalse(_stale_copy(src, dst))
            Path(src).write_bytes(b"v2-new")  # Windows update
            self.assertTrue(_stale_copy(src, dst))

    @unittest.skipUnless(sys.platform == "win32", "Windows-only")
    def test_focus_contains(self):
        from python_computer_use.providers.windows import WindowsProvider

        class FNode:
            def __init__(self, name, aid, rid, ctype, parent=None):
                self.CurrentName = name
                self.CurrentAutomationId = aid
                self.CurrentRuntimeId = rid
                self.CurrentControlType = ctype
                self._parent = parent

            def GetRuntimeId(self):
                return self.CurrentRuntimeId

        class FAuto:
            def __init__(self, focused):
                self._focused = focused

            def GetFocusedElement(self):
                return self._focused

        class FWalker:
            def __init__(self, cache_raises=False):
                self._cache_raises = cache_raises
                self.cache_calls = 0

            def GetParentElement(self, node):
                return node._parent if node._parent is not None else None

            def GetParentElementBuildCache(self, node, request):
                self.cache_calls += 1
                if self._cache_raises:
                    raise OSError("cache refused")
                return self.GetParentElement(node)

        prov = WindowsProvider()
        prov._uia = type(
            "U",
            (),
            {
                "mod": type("M", (), {})(),
                "walker": None,
                "cache": None,
                "probe": None,
                "rid_probe": None,
                "focus": None,
                "parent_probe": None,
            },
        )()
        prov._uia.auto = FAuto(None)
        prov._uia.walker = FWalker()

        edit = Element(
            "e1",
            "edit",
            "Title",
            "edtTitle",
            True,
            Rect(0, 0, 10, 10),
            None,
            "w1",
            ("edit", "Title", "edtTitle"),
            runtime_id=(1, 2, 5),
        )
        # No focus -> None (unverified).
        self.assertIsNone(prov.focus_contains(edit))
        # Fast path: focus is the element itself.
        prov._uia.auto = FAuto(FNode("Title", "edtTitle", (1, 2, 5), 50004))
        self.assertTrue(prov.focus_contains(edit))
        # Fast path without RuntimeId: identity match suffices.
        edit_norid = Element(
            "e2",
            "edit",
            "Title",
            "edtTitle",
            True,
            Rect(0, 0, 10, 10),
            None,
            "w1",
            ("edit", "Title", "edtTitle"),
        )
        self.assertTrue(prov.focus_contains(edit_norid))
        # Identity match but different RuntimeId (duplicate): -> None.
        prov._uia.auto = FAuto(FNode("Title", "edtTitle", (1, 2, 99), 50004))
        self.assertIsNone(prov.focus_contains(edit))
        prov._uia.auto = FAuto(FNode("Title", "edtTitle", (1, 2, 5), 50004))
        # Descendant: parent chain reaches the element's RuntimeId.
        inner = FNode(
            "doc", "", (1, 2, 6), 50030, parent=FNode("Title", "edtTitle", (1, 2, 5), 50004)
        )
        prov._uia.auto = FAuto(inner)
        self.assertTrue(prov.focus_contains(edit))
        # Window boundary: focus in another window -> False.
        other = FNode("OK", "CloseButton", (9, 9, 1), 50000, parent=FNode("Win", "", (9, 9), 50032))
        prov._uia.auto = FAuto(other)
        self.assertFalse(prov.focus_contains(edit))
        # Walks to desktop root without hitting target -> None.
        deep = FNode("a", "", (3, 3, 1), 50020, parent=FNode("b", "", (3, 3), 50033))
        prov._uia.auto = FAuto(deep)
        self.assertIsNone(prov.focus_contains(edit))
        # Cached parent read fails -> falls back to the plain parent read.
        walker = FWalker(cache_raises=True)
        prov._uia.walker = walker
        prov._uia.parent_probe = object()
        inner = FNode(
            "doc", "", (1, 2, 6), 50030, parent=FNode("Title", "edtTitle", (1, 2, 5), 50004)
        )
        prov._uia.auto = FAuto(inner)
        self.assertTrue(prov.focus_contains(edit))
        self.assertEqual(walker.cache_calls, 1)
        prov._uia.parent_probe = None

    def test_create_provider(self):
        import platform

        from python_computer_use.providers import create_provider
        from python_computer_use.providers.base import ProviderError

        system = platform.system()
        if system == "Windows":
            self.assertIsInstance(create_provider().platform_name, str)
        elif system == "Darwin":
            # A real Mac without Accessibility permission legitimately refuses.
            with contextlib.suppress(ProviderError):
                self.assertEqual(create_provider().platform_name, "macos")
        else:
            with self.assertRaises(ProviderError):
                create_provider()

    def test_create_provider_unsupported_platforms(self):
        from unittest.mock import patch

        from python_computer_use.providers import create_provider
        from python_computer_use.providers.base import ProviderError

        for system in ("Linux", "FreeBSD"):
            with patch("platform.system", return_value=system):
                with self.assertRaises(ProviderError) as ctx:
                    create_provider()
                self.assertIn(system, str(ctx.exception))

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
        from python_computer_use.providers.windows._uia import _element_props, _walk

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


class MonitorGeometryTests(unittest.TestCase):
    LEFT = Monitor(Rect(0, 0, 1920, 1080), True, "left")
    RIGHT = Monitor(Rect(1920, 0, 1920, 1080), False, "right")

    def test_screenshot_to_desktop(self):
        shot = Screenshot(b"", Rect(100, 50, 1000, 500), scale=0.5)
        self.assertEqual(shot.to_desktop(0, 0), Point(101, 51))
        self.assertEqual(shot.to_desktop(250, 100), Point(601, 251))
        self.assertEqual(shot.to_desktop(499, 249), Point(1099, 549))
        native = Screenshot(b"", Rect(-1920, 0, 1920, 1080))
        self.assertEqual(native.to_desktop(7, 9), Point(-1913, 9))
        for x, y in ((500, 0), (0, 250), (-1, 0)):
            with self.assertRaises(ValueError):
                shot.to_desktop(x, y)

    def test_input_axis_maps_first_and_last_pixel(self):
        # Virtual desktop spanning a left monitor at -1920 and the primary.
        self.assertEqual(input_axis(-1920, -1920, 3840), 0)
        self.assertEqual(input_axis(1919, -1920, 3840), 65535)
        self.assertEqual(input_axis(0, -1920, 3840), round(1920 * 65535 / 3839))
        # Round trip lands on the same pixel.
        for x in (-1920, -1, 0, 1, 777, 1919):
            n = input_axis(x, -1920, 3840)
            self.assertEqual(round(n * 3839 / 65535) - 1920, x)

    def test_pack_point_keeps_negative_words(self):
        self.assertEqual(pack_point(5, 7), 0x0007_0005)
        self.assertEqual(pack_point(-1, -2), 0xFFFE_FFFF)
        lparam = pack_point(-300, 40)

        # Windows reads them back with GET_X/Y_LPARAM (signed 16-bit words).
        def signed(word):
            return word - 0x10000 if word & 0x8000 else word

        self.assertEqual((signed(lparam & 0xFFFF), signed(lparam >> 16)), (-300, 40))

    def test_input_axis_clamps_and_handles_degenerate_sizes(self):
        self.assertEqual(input_axis(-5000, 0, 1920), 0)
        self.assertEqual(input_axis(5000, 0, 1920), 65535)
        self.assertEqual(input_axis(0, 0, 1), 0)

    def test_overlap_area(self):
        self.assertEqual(overlap_area(Rect(0, 0, 100, 100), Rect(50, 50, 100, 100)), 2500)
        self.assertEqual(overlap_area(Rect(0, 0, 100, 100), Rect(100, 0, 100, 100)), 0)
        self.assertEqual(overlap_area(Rect(0, 0, 100, 100), Rect(200, 200, 10, 10)), 0)

    def test_monitor_for_picks_largest_overlap(self):
        wide = Rect(1820, 100, 200, 200)  # 100px on each monitor
        self.assertIs(monitor_for(Rect(1900, 100, 100, 100), [self.LEFT, self.RIGHT]), self.RIGHT)
        self.assertIs(monitor_for(wide, [self.LEFT, self.RIGHT]), self.LEFT)

    def test_monitor_for_offscreen_rect_is_none(self):
        self.assertIsNone(monitor_for(Rect(-5000, -5000, 10, 10), [self.LEFT, self.RIGHT]))

    def test_monitor_for_falls_back_to_the_centre(self):
        # A zero-size rect has no overlap area; its centre decides.
        self.assertIs(monitor_for(Rect(2000, 500, 0, 0), [self.LEFT, self.RIGHT]), self.RIGHT)

    def test_placement_centres_and_clamps(self):
        self.assertEqual(placement(Rect(0, 0, 800, 600), self.RIGHT), Rect(2480, 240, 800, 600))
        self.assertEqual(placement(Rect(0, 0, 4000, 3000), self.RIGHT), Rect(1920, 0, 1920, 1080))

    def test_monitor_away_from_is_none_when_no_move_is_needed(self):
        self.assertIsNone(
            monitor_away_from([self.LEFT], avoid=Rect(0, 0, 10, 10), current=Rect(0, 0, 10, 10))
        )
        self.assertIsNone(
            monitor_away_from([self.LEFT, self.RIGHT], avoid=None, current=Rect(0, 0, 9, 9))
        )
        # Window already on the monitor without the terminal.
        self.assertIsNone(
            monitor_away_from(
                [self.LEFT, self.RIGHT],
                avoid=Rect(0, 0, 100, 100),
                current=Rect(2000, 200, 100, 100),
            )
        )

    def test_monitor_away_from_moves_off_the_terminal_monitor(self):
        target = monitor_away_from(
            [self.LEFT, self.RIGHT], avoid=Rect(0, 0, 100, 100), current=Rect(200, 200, 100, 100)
        )
        self.assertIs(target, self.RIGHT)

    def test_monitor_away_from_ignores_an_off_screen_terminal(self):
        self.assertIsNone(
            monitor_away_from(
                [self.LEFT, self.RIGHT],
                avoid=Rect(-9000, -9000, 10, 10),
                current=Rect(0, 0, 10, 10),
            )
        )

    def test_monitor_away_from_prefers_a_monitor_the_terminal_does_not_touch(self):
        top = Monitor(Rect(0, 0, 1000, 1000), True, "top")
        beside = Monitor(Rect(1000, 0, 1000, 1000), False, "beside")
        far = Monitor(Rect(2000, 0, 800, 600), False, "far")
        # The terminal window straddles the first two monitors; the smaller
        # third monitor still wins because the terminal is not visible there.
        target = monitor_away_from(
            [top, beside, far], avoid=Rect(0, 0, 1200, 1000), current=Rect(100, 100, 400, 300)
        )
        self.assertIs(target, far)

    def test_monitor_away_from_uses_the_roomiest_monitor(self):
        small = Monitor(Rect(1920, 0, 800, 600), False, "small")
        big = Monitor(Rect(2720, 0, 1920, 1080), False, "big")
        target = monitor_away_from(
            [self.LEFT, small, big], avoid=Rect(0, 0, 100, 100), current=Rect(200, 200, 100, 100)
        )
        self.assertIs(target, big)


if __name__ == "__main__":
    unittest.main()
