"""macOS provider logic against fake PyObjC modules (runs on any platform)."""

from __future__ import annotations

import sys
import unittest
from collections import OrderedDict
from typing import Any
from unittest.mock import patch

from python_computer_use.core.types import Element, Rect
from python_computer_use.providers._common import SharedProvider
from python_computer_use.providers.base import OutcomeUnknownError, ProviderError
from tests._macos_modules import load_fake


def _element() -> Element:
    return Element(
        ref="e1",
        role="button",
        name="OK",
        automation_id="",
        enabled=True,
        rect=Rect(0, 0, 10, 10),
        parent_ref=None,
        window_id="w1",
        identity=("button", "OK", ""),
    )


class MacOSProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.macos, self.fakes = load_fake()
        self.quartz = self.fakes["Quartz"]
        self.ax = self.fakes["ApplicationServices"]
        # Record (keycode, down, flags) for each posted keyboard event.
        self.keys: list[tuple[int, bool, int]] = []

        def create(_src: Any, code: int, down: bool) -> dict[str, Any]:
            return {"code": code, "down": down, "flags": 0}

        def set_flags(event: dict[str, Any], flags: int) -> None:
            event["flags"] = flags

        def post(_tap: Any, event: Any) -> None:
            if isinstance(event, dict):
                self.keys.append((event["code"], event["down"], event["flags"]))

        self.quartz.CGEventCreateKeyboardEvent.side_effect = create
        self.quartz.CGEventSetFlags.side_effect = set_flags
        self.quartz.CGEventPost.side_effect = post
        # Skip __init__ (permission check); the tests below cover it separately.
        self.provider = self.macos.MacOSProvider.__new__(self.macos.MacOSProvider)
        SharedProvider.__init__(self.provider)  # node cache + names, as __init__ sets them

    # --- 1: modifier flags -------------------------------------------------

    def test_cmd_s_uses_cgevent_flag_masks(self) -> None:
        self.provider.press_key("cmd+s")
        cmd = 1 << 20
        self.assertEqual(
            self.keys,
            [(55, True, cmd), (1, True, cmd), (1, False, cmd), (55, False, 0)],
        )

    def test_modifier_flags_accumulate_and_release_in_reverse(self) -> None:
        self.provider.press_key("ctrl+shift+t")
        ctrl, shift = 1 << 18, 1 << 17
        self.assertEqual(
            self.keys,
            [
                (59, True, ctrl),
                (56, True, ctrl | shift),
                (17, True, ctrl | shift),
                (17, False, ctrl | shift),
                (56, False, ctrl),
                (59, False, 0),
            ],
        )

    def test_modifiers_released_when_posting_fails(self) -> None:
        calls = {"n": 0}
        original = self.quartz.CGEventPost.side_effect

        def flaky(tap: Any, event: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 2:  # the S keydown
                raise RuntimeError("boom")
            original(tap, event)

        self.quartz.CGEventPost.side_effect = flaky
        with self.assertRaises(RuntimeError):
            self.provider.press_key("cmd+s")
        self.assertEqual(self.keys[-1], (55, False, 0))

    # --- 6: key map parity -------------------------------------------------

    def test_delete_is_forward_delete_and_backspace_is_51(self) -> None:
        fn = 1 << 23  # forward delete is a Fn-layer key on Mac keyboards
        for key, code, flags in (("delete", 117, fn), ("del", 117, fn), ("backspace", 51, 0)):
            self.keys.clear()
            self.provider.press_key(key)
            self.assertEqual(self.keys, [(code, True, flags), (code, False, flags)], key)

    def test_named_physical_keys(self) -> None:
        for key, code in (("plus", 24), ("minus", 27), ("comma", 43), ("period", 47)):
            self.keys.clear()
            self.provider.press_key(key)
            self.assertEqual(self.keys[0][0], code, key)

    def test_shifted_character_adds_shift(self) -> None:
        shift = 1 << 17
        self.provider.press_key("@")
        self.assertEqual(
            self.keys, [(56, True, shift), (19, True, shift), (19, False, shift), (56, False, 0)]
        )

    def test_ctrl_plus_plus_resolves_to_shift_equals(self) -> None:
        self.provider.press_key("ctrl++")
        self.assertIn((24, True, (1 << 18) | (1 << 17)), self.keys)

    def test_explicit_shift_not_doubled_for_shifted_char(self) -> None:
        self.provider.press_key("shift+@")
        self.assertEqual([k for k in self.keys if k[0] == 56 and k[1]], [(56, True, 1 << 17)])

    def test_lone_modifier_is_pressed(self) -> None:
        self.provider.press_key("shift")
        self.assertEqual(self.keys, [(56, True, 1 << 17), (56, False, 0)])

    def test_win_maps_to_command(self) -> None:
        self.provider.press_key("win+space")
        self.assertEqual(self.keys[0], (55, True, 1 << 20))

    def test_unknown_key_raises_provider_error(self) -> None:
        with self.assertRaises(ProviderError):
            self.provider.press_key("ctrl+nosuchkey")
        self.assertEqual(self.keys, [])

    # --- 8: UTF-16 length --------------------------------------------------

    def test_type_text_passes_utf16_length(self) -> None:
        self.provider.type_text("a\U0001f600")
        lengths = [c.args[1] for c in self.quartz.CGEventKeyboardSetUnicodeString.call_args_list]
        self.assertEqual(lengths, [1, 1, 2, 2])

    # --- 7: horizontal scroll ----------------------------------------------

    def test_horizontal_scroll_positive_dx_scrolls_right(self) -> None:
        self.provider.scroll(5, 5, dx=3)
        call = self.quartz.CGEventCreateScrollWheelEvent.call_args
        self.assertEqual(call.args[2:], (2, 0, -3))

    def test_vertical_scroll_sign_unchanged(self) -> None:
        self.provider.scroll(5, 5, dy=-2)
        call = self.quartz.CGEventCreateScrollWheelEvent.call_args
        self.assertEqual(call.args[2:], (1, -2))

    # --- 3: outcome of issued actions --------------------------------------

    def _press(self, result: Any) -> None:
        node = object()
        self.provider._window_element = lambda _wid: object()
        self.provider._locate = lambda *_a, **_k: node
        self.ax.AXUIElementCopyActionNames.return_value = (0, ["AXPress"])
        if isinstance(result, Exception):
            self.ax.AXUIElementPerformAction.side_effect = result
        else:
            self.ax.AXUIElementPerformAction.return_value = result
        self.provider.click_element(_element())

    def test_press_success(self) -> None:
        self._press(0)

    def test_press_cannot_complete_is_outcome_unknown(self) -> None:
        with self.assertRaises(OutcomeUnknownError):
            self._press(-25204)  # kAXErrorCannotComplete

    def test_press_raising_is_outcome_unknown(self) -> None:
        with self.assertRaises(OutcomeUnknownError):
            self._press(RuntimeError("bridge"))

    def test_press_refused_is_plain_provider_error(self) -> None:
        with self.assertRaises(ProviderError) as ctx:
            self._press(-25206)  # kAXErrorActionUnsupported
        self.assertNotIsInstance(ctx.exception, OutcomeUnknownError)
        self.assertIn("action_unsupported", str(ctx.exception))

    def test_toggle_cannot_complete_is_outcome_unknown(self) -> None:
        self.provider._window_element = lambda _wid: object()
        self.provider._locate = lambda *_a, **_k: object()
        self.ax.AXUIElementPerformAction.return_value = -25204
        with (
            self.macos.patch("_ax_role", lambda _n: "checkbox"),
            self.assertRaises(OutcomeUnknownError),
        ):
            self.provider.toggle(_element())

    # --- 4: messaging timeout ----------------------------------------------

    def test_init_sets_messaging_timeout(self) -> None:
        self.ax.AXIsProcessTrusted.return_value = True
        provider = self.macos.MacOSProvider()
        self.ax.AXUIElementSetMessagingTimeout.assert_called_once_with(
            provider._system_wide, self.macos._AX_MESSAGING_TIMEOUT_S
        )

    def test_init_survives_timeout_failure(self) -> None:
        self.ax.AXIsProcessTrusted.return_value = True
        self.ax.AXUIElementSetMessagingTimeout.side_effect = RuntimeError("old pyobjc")
        self.macos.MacOSProvider()

    def test_init_refuses_without_permission(self) -> None:
        from python_computer_use.providers.base import ProviderUnavailableError

        self.ax.AXIsProcessTrusted.return_value = False
        with self.assertRaises(ProviderUnavailableError):
            self.macos.MacOSProvider()

    # --- explicit flags on every key event ---------------------------------

    def test_every_key_event_sets_flags_explicitly(self) -> None:
        self.provider.press_key("cmd+s")
        self.provider.type_text("x")
        # 4 chord events + 2 text events, each with an explicit SetFlags.
        self.assertEqual(len(self.keys), 6)
        self.assertEqual(self.quartz.CGEventSetFlags.call_count, 6)
        self.assertEqual(self.quartz.CGEventSetFlags.call_args_list[-1].args[1], 0)

    # --- attribute writes share the action outcome rules -------------------

    def _write(self, method: str, *args: Any) -> None:
        self.provider._window_element = lambda _wid: object()
        self.provider._locate = lambda *_a, **_k: object()
        self.ax.AXUIElementCopyActionNames.return_value = (0, [])
        getattr(self.provider, method)(_element(), *args)

    def test_set_value_cannot_complete_is_outcome_unknown(self) -> None:
        self.ax.AXUIElementSetAttributeValue.return_value = -25204
        with self.assertRaises(OutcomeUnknownError):
            self._write("set_value", "hi")

    def test_set_value_refused_is_plain_provider_error(self) -> None:
        self.ax.AXUIElementSetAttributeValue.return_value = -25205
        with self.assertRaises(ProviderError) as ctx:
            self._write("set_value", "hi")
        self.assertNotIsInstance(ctx.exception, OutcomeUnknownError)
        self.assertIn("attribute_unsupported", str(ctx.exception))

    def test_expand_fallback_raising_is_outcome_unknown(self) -> None:
        self.ax.AXUIElementSetAttributeValue.side_effect = RuntimeError("bridge")
        with self.assertRaises(OutcomeUnknownError):
            self._write("expand")

    # --- window liveness ----------------------------------------------------

    def _window(self, err: int, pid_alive: bool = True) -> Any:
        self.provider._windows = {"w1": (object(), 42)}
        self.provider._ids = {(42, 7): "w1"}
        self.provider._names = {}
        self.provider._node_cache = {}
        self.ax.AXUIElementCopyAttributeValue.return_value = (err, "AXWindow")
        with patch("psutil.pid_exists", return_value=pid_alive):
            return self.provider._window_element("w1")

    def test_live_window_is_returned(self) -> None:
        self.assertIsNotNone(self._window(0))

    def test_busy_window_keeps_its_id(self) -> None:
        from python_computer_use.providers.base import WindowNotFoundError

        with self.assertRaises(ProviderError) as ctx:
            self._window(-25204)  # cannot_complete: busy, not closed
        self.assertNotIsInstance(ctx.exception, WindowNotFoundError)
        self.assertIn("w1", self.provider._windows)

    def test_invalid_window_is_forgotten(self) -> None:
        from python_computer_use.providers.base import WindowNotFoundError

        with self.assertRaises(WindowNotFoundError):
            self._window(-25202)  # kAXErrorInvalidUIElement
        self.assertNotIn("w1", self.provider._windows)
        self.assertEqual(self.provider._ids, {})

    def test_window_of_quit_app_is_forgotten(self) -> None:
        from python_computer_use.providers.base import WindowNotFoundError

        with self.assertRaises(WindowNotFoundError):
            self._window(-25204, pid_alive=False)

    # --- focus check ---------------------------------------------------------

    def _focus(self, focused_rid: tuple[int, ...], element_rid: tuple[int, ...]) -> Any:
        el = _element()
        el.identity = ("edit", "", "")
        el.runtime_id = element_rid
        focused = object()
        self.provider._focused_element = lambda: focused
        m = self.macos
        with (
            m.patch("_ax_runtime_id", lambda n: focused_rid if n is focused else (0,)),
            m.patch("_ax_identity", lambda _n: ("edit", "", "")),
            m.patch("_ax_get", lambda _n, _a: (False, None)),
        ):
            return self.provider.focus_contains(el)

    def test_focus_same_identity_other_control_is_not_true(self) -> None:
        self.assertIsNone(self._focus(focused_rid=(2,), element_rid=(1,)))

    def test_focus_on_the_control_itself(self) -> None:
        self.assertTrue(self._focus(focused_rid=(1,), element_rid=(1,)))

    def test_focus_identity_accepted_without_runtime_id(self) -> None:
        self.assertTrue(self._focus(focused_rid=(2,), element_rid=()))

    # --- re-location ----------------------------------------------------------

    def test_under_root_uses_cfequal_not_hash(self) -> None:
        self.fakes["CoreFoundation"].CFEqual.side_effect = lambda a, b: a is b
        root, node, stranger = object(), object(), object()
        self._attrs({(id(node), "AXParent"): root})
        # Equal hashes everywhere: only CFEqual can tell the stranger apart.
        with self.macos.patch("_ax_runtime_id", lambda _n: (1,)):
            self.assertTrue(self.provider._under_root(node, root))
            self.assertFalse(self.provider._under_root(stranger, root))

    def test_focus_uses_cached_node_over_colliding_hash(self) -> None:
        self.fakes["CoreFoundation"].CFEqual.side_effect = lambda a, b: a is b
        el = _element()
        el.identity = ("edit", "", "")
        el.runtime_id = (1,)
        real, focused_other = object(), object()
        self.provider._node_cache[(el.window_id, el.runtime_id)] = real
        self.provider._focused_element = lambda: focused_other
        self._attrs({})
        m = self.macos
        with (
            m.patch("_ax_runtime_id", lambda _n: (1,)),  # hash collision
            m.patch("_ax_identity", lambda _n: ("edit", "", "")),
        ):
            self.assertIsNone(self.provider.focus_contains(el))

    def test_apidisabled_window_read_is_provider_unavailable(self) -> None:
        from python_computer_use.providers.base import ProviderUnavailableError

        self.ax.AXIsProcessTrusted.return_value = False
        with self.assertRaises(ProviderUnavailableError):
            self._window(-25211)

    def test_empty_window_list_rechecks_permission(self) -> None:
        from python_computer_use.providers.base import ProviderUnavailableError

        self._fresh()
        self._attrs({})
        self.ax.AXIsProcessTrusted.return_value = False
        with (
            self.macos.patch("_window_owner_pids", lambda: [1]),
            self.assertRaises(ProviderUnavailableError),
        ):
            self.provider.list_windows()

    def test_floating_panel_over_target_refuses_click(self) -> None:
        with self.assertRaises(ProviderError):
            self._fallback_click(where="other_window", subrole="AXFloatingWindow")

    def test_fallback_click_hit_on_enclosing_row_is_allowed(self) -> None:
        self.assertEqual(self._fallback_click(where="ancestor"), [(50, 50)])

    def test_fallback_click_hit_on_window_itself_is_refused(self) -> None:
        with self.assertRaises(ProviderError):
            self._fallback_click(where="root")

    def test_locate_finds_original_after_two_identical_controls(self) -> None:
        nodes = {name: object() for name in ("root", "a", "b", "orig")}
        children = {nodes["root"]: [nodes["a"], nodes["b"], nodes["orig"]]}
        el = _element()
        el.runtime_id = (9,)
        m = self.macos
        with (
            m.patch("_ax_children_checked", lambda n: (children.get(n, []), True)),
            m.patch(
                "_ax_identity", lambda n: ("pane", "", "") if n is nodes["root"] else el.identity
            ),
            m.patch("_ax_role", lambda n: "pane" if n is nodes["root"] else el.role),
            m.patch("_ax_runtime_id", lambda n: (9,) if n is nodes["orig"] else (1,)),
        ):
            self.assertIs(self.provider._locate_walk(nodes["root"], el), nodes["orig"])

    def test_locate_identical_controls_without_original_is_ambiguous(self) -> None:
        from python_computer_use.providers.base import AmbiguousElementError

        nodes = {name: object() for name in ("root", "a", "b")}
        children = {nodes["root"]: [nodes["a"], nodes["b"]]}
        el = _element()
        el.runtime_id = (9,)
        m = self.macos
        with (
            m.patch("_ax_children_checked", lambda n: (children.get(n, []), True)),
            m.patch(
                "_ax_identity", lambda n: ("pane", "", "") if n is nodes["root"] else el.identity
            ),
            m.patch("_ax_role", lambda n: "pane" if n is nodes["root"] else el.role),
            m.patch("_ax_runtime_id", lambda _n: (1,)),
            self.assertRaises(AmbiguousElementError),
        ):
            self.provider._locate_walk(nodes["root"], el)

    # --- mouse buttons and methods --------------------------------------------

    def _mouse_calls(self) -> list[tuple[Any, Any]]:
        return [(c.args[1], c.args[3]) for c in self.quartz.CGEventCreateMouseEvent.call_args_list]

    def test_middle_click_uses_other_mouse_events(self) -> None:
        q = self.quartz
        self.provider.click(1, 2, button="middle")
        self.assertEqual(
            self._mouse_calls(),
            [
                (q.kCGEventMouseMoved, q.kCGMouseButtonCenter),
                (q.kCGEventOtherMouseDown, q.kCGMouseButtonCenter),
                (q.kCGEventOtherMouseUp, q.kCGMouseButtonCenter),
            ],
        )

    def test_middle_drag_uses_other_mouse_dragged(self) -> None:
        q = self.quartz
        with patch("time.sleep"):
            self.provider.drag(self.macos.Point(0, 0), self.macos.Point(3, 0), button="middle")
        kinds = {kind for kind, _btn in self._mouse_calls()}
        self.assertIn(q.kCGEventOtherMouseDragged, kinds)
        self.assertNotIn(q.kCGEventLeftMouseDown, kinds)

    def test_unknown_button_raises_and_posts_nothing(self) -> None:
        with self.assertRaises(ProviderError):
            self.provider.click(1, 2, button="fourth")
        self.quartz.CGEventPost.assert_not_called()

    def test_unknown_method_raises(self) -> None:
        for call in (
            lambda: self.provider.click(1, 2, method="bogus"),
            lambda: self.provider.double_click(1, 2, method="bogus"),
            lambda: self.provider.scroll(1, 2, dy=1, method="bogus"),
        ):
            with self.assertRaises(ProviderError):
                call()
        self.quartz.CGEventPost.assert_not_called()

    # --- state vocabulary -------------------------------------------------------

    def _states(self, role: str, value: str | None, attrs: dict[str, Any]) -> tuple[str, ...]:
        def get(_el: Any, attr: str) -> tuple[bool, Any]:
            return (attr in attrs, attrs.get(attr))

        with self.macos.patch("_ax_get", get):
            return self.macos._ax_states(object(), role, value)

    def test_checkbox_states_match_windows_vocabulary(self) -> None:
        for value, expected in (("1", "checked"), ("0", "unchecked"), ("2", "indeterminate")):
            self.assertEqual(self._states("checkbox", value, {}), (expected,), value)

    def test_focus_is_not_a_state(self) -> None:
        self.assertEqual(self._states("checkbox", "0", {"AXFocused": True}), ("unchecked",))

    # --- scroll into view ---------------------------------------------------------

    def _scroll_into_view(self, actions: list[str]) -> None:
        self.provider._window_element = lambda _wid: object()
        self.provider._locate = lambda *_a, **_k: object()
        self.ax.AXUIElementCopyActionNames.return_value = (0, actions)
        self.ax.AXUIElementPerformAction.return_value = 0
        self.provider.scroll_into_view(_element())

    def test_scroll_into_view_uses_ax_action(self) -> None:
        self._scroll_into_view(["AXScrollToVisible"])
        self.assertEqual(self.ax.AXUIElementPerformAction.call_args.args[1], "AXScrollToVisible")

    def test_scroll_into_view_unsupported_is_provider_error(self) -> None:
        with self.assertRaises(ProviderError):
            self._scroll_into_view(["AXPress"])
        self.ax.AXUIElementPerformAction.assert_not_called()

    # --- find / children cache nodes; capped misses ------------------------------

    def _tree(self, n_children: int) -> tuple[Any, list[Any]]:
        root = object()
        kids = [object() for _ in range(n_children)]
        m = self.macos
        self.provider._windows = {"w1": (root, 1)}
        self.provider._node_cache = OrderedDict()
        self.provider._window_element = lambda _wid: root
        self._patches = [
            m.patch("_ax_children_checked", lambda n: (kids if n is root else [], True)),
            m.patch("_ax_children", lambda n: kids if n is root else []),
            m.patch("_ax_rect", lambda _n: m.Rect(0, 0, 10, 10)),
            m.patch("_ax_role", lambda n: "window" if n is root else "button"),
            m.patch("_ax_name", lambda n, _r=None: "" if n is root else "OK"),
            m.patch("_ax_identifier", lambda _n: ""),
            m.patch("_ax_value", lambda _n: None),
            m.patch("_ax_enabled", lambda _n: True),
            m.patch("_ax_help", lambda _n: ""),
            m.patch("_ax_actions", lambda _n: set()),
            m.patch("_ax_states", lambda *_a: ()),
            m.patch("_ax_runtime_id", lambda n: (id(n),)),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        return root, kids

    def test_find_elements_caches_found_nodes(self) -> None:
        _root, kids = self._tree(2)
        found = self.provider.find_elements("w1", role="button", name="OK")
        self.assertEqual(len(found), 2)
        self.assertEqual(
            set(self.provider._node_cache.values()), set(kids), "found nodes must be cached"
        )

    def test_get_children_caches_nodes(self) -> None:
        _root, kids = self._tree(3)
        parent = _element()
        parent.identity = ("window", "", "")
        self.provider._locate = lambda *_a, **_k: _root
        self.provider.get_children(parent)
        self.assertEqual(set(self.provider._node_cache.values()), set(kids))

    def test_find_elements_capped_miss_is_search_cap(self) -> None:
        from python_computer_use.providers.base import SearchCapError

        self._tree(5)
        with (
            self.macos.patch("_LOCATE_MAX_ELEMENTS", 2),
            self.assertRaises(SearchCapError),
        ):
            self.provider.find_elements("w1", role="button", name="Missing")

    def test_find_elements_uncapped_miss_is_empty(self) -> None:
        self._tree(2)
        self.assertEqual(self.provider.find_elements("w1", role="button", name="Missing"), [])

    # --- key flags --------------------------------------------------------------

    def test_arrow_carries_numeric_pad_and_fn_flags(self) -> None:
        self.provider.press_key("shift+left")
        shift, pad_fn = 1 << 17, (1 << 21) | (1 << 23)
        self.assertIn((123, True, shift | pad_fn), self.keys)
        self.assertIn((123, False, shift | pad_fn), self.keys)
        self.assertEqual(self.keys[-1], (56, False, 0))

    def test_letters_carry_no_extra_flags(self) -> None:
        self.provider.press_key("a")
        self.assertEqual(self.keys, [(0, True, 0), (0, False, 0)])

    # --- screenshot rect ----------------------------------------------------------

    def test_full_screenshot_rect_is_the_grabbed_monitor(self) -> None:
        import types

        from PIL import Image

        mon = {"left": -1440, "top": 0, "width": 2880, "height": 900}

        class FakeMSS:
            monitors = [mon]

            def __enter__(self) -> FakeMSS:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def grab(self, _m: Any) -> Any:
                img = Image.new("RGBA", (5760, 1800))
                return types.SimpleNamespace(size=img.size, bgra=img.tobytes())

        fake = types.SimpleNamespace(MSS=FakeMSS)
        with patch.dict(sys.modules, {"mss": fake}):
            shot = self.provider.screenshot()
        self.assertEqual(shot.rect, self.macos.Rect(-1440, 0, 2880, 900))
        self.assertEqual(shot.scale, 2.0)

    # --- window identity, activity, listing -------------------------------------

    def _attrs(self, table: dict[tuple[int, str], Any]) -> None:
        """Serve _ax_get from {(id(node), attr): value}; missing = unsupported."""

        def get(node: Any, attr: str) -> tuple[bool, Any]:
            key = (id(node), attr)
            return (key in table, table.get(key))

        p = self.macos.patch("_ax_get", get)
        p.start()
        self.addCleanup(p.stop)

    def _fresh(self) -> None:
        self.provider._windows = {}
        self.provider._ids = {}
        self.provider._names = {}
        self.provider._next_id = 1
        self.provider._node_cache = OrderedDict()
        self.provider._system_wide = object()
        self.fakes["CoreFoundation"].CFEqual.side_effect = lambda a, b: a is b
        self.ax.AXUIElementGetPid.return_value = (0, 42)

    def test_windows_without_number_get_distinct_ids(self) -> None:
        self._fresh()
        self._attrs({})
        a, b = object(), object()
        wa, wb = self.provider._register_window(a), self.provider._register_window(b)
        self.assertNotEqual(wa, wb)
        self.assertEqual(self.provider._register_window(a), wa)

    def test_window_number_is_used_when_present(self) -> None:
        self._fresh()
        a, a_again = object(), object()  # two wrappers, same CGWindowID
        self._attrs({(id(a), "AXWindowNumber"): 7, (id(a_again), "AXWindowNumber"): 7})
        self.assertEqual(self.provider._register_window(a), self.provider._register_window(a_again))

    def _two_windows(self, active_is_a: bool) -> tuple[Any, Any, Any]:
        self._fresh()
        app, a, b = object(), object(), object()
        sw = self.provider._system_wide
        self._attrs(
            {
                (id(sw), "AXFocusedApplication"): app,
                (id(app), "AXFocusedWindow"): a if active_is_a else None,
                (id(app), "AXWindows"): [a, b],
            }
        )
        m = self.macos
        for name, fn in (
            ("_ax_rect", lambda _n: m.Rect(0, 0, 100, 100)),
            ("_ax_name", lambda _n, _r=None: "t"),
            ("_process_name", lambda _pid: "App"),
            ("_window_owner_pids", lambda: [42]),
        ):
            p = m.patch(name, fn)
            p.start()
            self.addCleanup(p.stop)
        self.ax.AXUIElementCreateApplication.return_value = app
        return app, a, b

    def test_only_the_frontmost_focused_window_is_active(self) -> None:
        self._two_windows(active_is_a=True)
        infos = self.provider.list_windows()
        self.assertEqual([i.is_active for i in infos], [True, False])

    def test_no_window_active_when_frontmost_app_has_none(self) -> None:
        self._two_windows(active_is_a=False)
        self.assertEqual([i.is_active for i in self.provider.list_windows()], [False, False])

    def test_list_windows_uses_fresh_cgwindowlist_pids(self) -> None:
        self._two_windows(active_is_a=True)
        self.provider.list_windows()
        self.ax.AXUIElementCreateApplication.assert_called_with(42)
        self.fakes["AppKit"].NSWorkspace.sharedWorkspace.assert_not_called()

    def test_window_owner_pids_filters_layer_and_dedupes(self) -> None:
        q = self.quartz
        q.CGWindowListCopyWindowInfo.return_value = [
            {q.kCGWindowLayer: 0, q.kCGWindowOwnerPID: 5},
            {q.kCGWindowLayer: 25, q.kCGWindowOwnerPID: 6},
            {q.kCGWindowLayer: 0, q.kCGWindowOwnerPID: 5},
            {q.kCGWindowLayer: 0, q.kCGWindowOwnerPID: 7},
        ]
        self.assertEqual(self.macos._window_owner_pids(), [5, 7])

    def test_activate_unminimizes_and_uses_ax_frontmost(self) -> None:
        self._fresh()
        win, app = object(), object()
        self.provider._windows = {"w1": (win, 42)}
        self.provider._window_element = lambda _wid: win
        self._attrs({(id(win), "AXMinimized"): True})
        self.ax.AXUIElementCreateApplication.return_value = app
        self.ax.AXUIElementSetAttributeValue.return_value = 0
        self.ax.AXUIElementCopyActionNames.return_value = (0, ["AXRaise"])
        self.provider.activate_window("w1")
        writes = [
            (c.args[0], c.args[1], c.args[2])
            for c in self.ax.AXUIElementSetAttributeValue.call_args_list
        ]
        self.assertIn((win, "AXMinimized", False), writes)
        self.assertIn((app, "AXFrontmost", True), writes)
        self.fakes[
            "AppKit"
        ].NSRunningApplication.runningApplicationWithProcessIdentifier_.assert_not_called()

    def test_activate_falls_back_to_nsrunningapplication(self) -> None:
        self._fresh()
        win = object()
        self.provider._windows = {"w1": (win, 42)}
        self.provider._window_element = lambda _wid: win
        self._attrs({})
        self.ax.AXUIElementSetAttributeValue.return_value = -25200
        self.ax.AXUIElementCopyActionNames.return_value = (0, [])
        self.provider.activate_window("w1")
        lookup = self.fakes["AppKit"].NSRunningApplication.runningApplicationWithProcessIdentifier_
        lookup.assert_called_once_with(42)
        lookup.return_value.activateWithOptions_.assert_called_once()

    def test_monitors_come_from_coregraphics(self) -> None:
        q = self.quartz
        q.CGGetActiveDisplayList.return_value = (0, (1, 2), 2)
        q.CGMainDisplayID.return_value = 1

        def bounds(display: int) -> Any:
            import types

            x = 0 if display == 1 else -1920
            return types.SimpleNamespace(
                origin=types.SimpleNamespace(x=x, y=0),
                size=types.SimpleNamespace(width=1920, height=1080),
            )

        q.CGDisplayBounds.side_effect = bounds
        mons = self.provider.list_monitors()
        self.assertEqual([(m.rect.left, m.is_primary) for m in mons], [(0, True), (-1920, False)])
        self.fakes["AppKit"].NSScreen.screens.assert_not_called()

    # --- select / expand on rows ---------------------------------------------------

    def _row(self, attrs: dict[str, Any], actions: list[str]) -> Any:
        node = object()
        self.provider._window_element = lambda _wid: object()
        self.provider._locate = lambda *_a, **_k: node
        self._attrs({(id(node), k): v for k, v in attrs.items()})
        self.ax.AXUIElementCopyActionNames.return_value = (0, actions)
        self.ax.AXUIElementSetAttributeValue.return_value = 0
        self.ax.AXUIElementPerformAction.return_value = 0
        return node

    def test_select_row_without_press_sets_axselected(self) -> None:
        node = self._row({"AXSelected": False}, [])
        self.provider.select(_element())
        self.ax.AXUIElementSetAttributeValue.assert_called_once_with(node, "AXSelected", True)
        self.ax.AXUIElementPerformAction.assert_not_called()

    def test_select_tab_uses_press(self) -> None:
        node = self._row({}, ["AXPress"])
        self.provider.select(_element())
        self.ax.AXUIElementPerformAction.assert_called_once_with(node, "AXPress")

    def test_expand_outline_row_sets_axdisclosing(self) -> None:
        node = self._row({"AXDisclosing": False}, [])
        self.provider.expand(_element())
        self.ax.AXUIElementSetAttributeValue.assert_called_once_with(node, "AXDisclosing", True)

    def test_collapse_combobox_sets_axexpanded(self) -> None:
        node = self._row({"AXExpanded": True}, [])
        self.provider.collapse(_element())
        self.ax.AXUIElementSetAttributeValue.assert_called_once_with(node, "AXExpanded", False)

    def test_treeitem_state_from_axdisclosing(self) -> None:
        self.assertEqual(self._states("treeitem", None, {"AXDisclosing": True}), ("expanded",))
        self.assertEqual(self._states("group", None, {"AXDisclosing": True}), ())

    # --- coordinate-fallback click hit test ------------------------------------------

    def _fallback_click(
        self,
        hit_err: int = 0,
        hit_pid: int = 42,
        where: str = "target",
        subrole: str = "",
    ) -> list[tuple[int, int]]:
        """where: target | child (inside the target) | sibling | other_window."""
        self._fresh()
        root, node, child, sibling, other_window, row = (object() for _ in range(6))
        self.provider._window_element = lambda _wid: root
        self.provider._locate = lambda *_a, **_k: node
        self.ax.AXUIElementCopyActionNames.return_value = (0, [])
        hit = {
            "target": node,
            "child": child,
            "sibling": sibling,
            "other_window": sibling,
            "ancestor": row,
            "root": root,
        }[where]
        self.ax.AXUIElementCopyElementAtPosition.return_value = (hit_err, hit)
        self.ax.AXUIElementGetPid.side_effect = lambda n, _x: (0, hit_pid if n is hit else 42)
        hit_window = other_window if where == "other_window" else root
        self._attrs(
            {
                (id(hit), "AXWindow"): hit_window,
                (id(other_window), "AXSubrole"): subrole,
                (id(child), "AXParent"): node,
                (id(node), "AXParent"): row,
                (id(row), "AXParent"): root,
                (id(sibling), "AXParent"): root,
            }
        )
        m = self.macos
        p = m.patch("_ax_rect", lambda _n: m.Rect(0, 0, 100, 100))
        p.start()
        self.addCleanup(p.stop)
        clicks: list[tuple[int, int]] = []
        self.provider.click = lambda x, y, **_k: clicks.append((x, y))
        self.provider.click_element(_element())
        return clicks

    def test_fallback_click_on_target(self) -> None:
        self.assertEqual(self._fallback_click(where="target"), [(50, 50)])

    def test_fallback_click_inside_target(self) -> None:
        self.assertEqual(self._fallback_click(where="child"), [(50, 50)])

    def test_fallback_click_refuses_other_control_in_same_window(self) -> None:
        with self.assertRaises(ProviderError) as ctx:
            self._fallback_click(where="sibling")
        self.assertIn("another control", str(ctx.exception))

    def test_fallback_click_refuses_other_app(self) -> None:
        with self.assertRaises(ProviderError):
            self._fallback_click(hit_pid=99)

    def test_fallback_click_refuses_other_window_of_same_app(self) -> None:
        with self.assertRaises(ProviderError):
            self._fallback_click(where="other_window", subrole="AXStandardWindow")

    def test_fallback_click_allows_same_app_dialog(self) -> None:
        self.assertEqual(self._fallback_click(where="other_window", subrole="AXDialog"), [(50, 50)])

    def test_fallback_click_without_hit_test_keeps_rect_check(self) -> None:
        self.assertEqual(self._fallback_click(hit_err=-25208, where="sibling"), [(50, 50)])

    # --- focus walk stops at the real window ---------------------------------------

    def test_focus_walk_passes_sheets(self) -> None:
        el = _element()
        el.identity = ("window", "Doc", "")
        el.runtime_id = (1,)
        focused, sheet, window = object(), object(), object()
        self.provider._focused_element = lambda: focused
        rids = {id(focused): (3,), id(sheet): (2,), id(window): (1,)}
        self._attrs(
            {
                (id(focused), "AXParent"): sheet,
                (id(sheet), "AXParent"): window,
                (id(sheet), "AXRole"): "AXSheet",
                (id(window), "AXRole"): "AXWindow",
            }
        )
        m = self.macos
        with (
            m.patch("_ax_runtime_id", lambda n: rids[id(n)]),
            m.patch("_ax_identity", lambda _n: ("edit", "", "")),
        ):
            self.assertTrue(self.provider.focus_contains(el))

    # --- input events that could not be created ------------------------------------

    def test_failed_mouse_event_raises(self) -> None:
        self.quartz.CGEventCreateMouseEvent.return_value = None
        with self.assertRaises(ProviderError):
            self.provider.click(1, 1)

    def test_failed_text_event_raises(self) -> None:
        self.quartz.CGEventCreateKeyboardEvent.side_effect = None
        self.quartz.CGEventCreateKeyboardEvent.return_value = None
        with self.assertRaises(ProviderError):
            self.provider.type_text("a")

    def test_failure_after_the_first_event_is_outcome_unknown(self) -> None:
        from python_computer_use.providers.base import OutcomeUnknownError

        real = self.quartz.CGEventCreateKeyboardEvent.side_effect
        # Fail on the first event built after one was posted: "a" (down+up)
        # went out before "b"; ctrl went down before "s".
        for name, run, ok_events in (
            ("type_text", lambda: self.provider.type_text("ab"), 2),
            ("press_key", lambda: self.provider.press_key("ctrl+s"), 1),
        ):
            calls = {"n": 0}

            def fail_late(*args: Any, calls=calls, ok_events=ok_events) -> Any:
                calls["n"] += 1
                return None if calls["n"] > ok_events else real(*args)

            with self.subTest(name):
                self.quartz.CGEventCreateKeyboardEvent.side_effect = fail_late
                with self.assertRaises(OutcomeUnknownError):
                    run()
        self.quartz.CGEventCreateKeyboardEvent.side_effect = real

    def test_text_event_that_cannot_be_built_posts_nothing(self) -> None:
        from python_computer_use.providers.base import OutcomeUnknownError

        real = self.quartz.CGEventCreateKeyboardEvent.side_effect
        calls = {"n": 0}

        def up_fails(*args: Any) -> Any:
            calls["n"] += 1
            return None if calls["n"] == 2 else real(*args)

        self.quartz.CGEventCreateKeyboardEvent.side_effect = up_fails
        with self.assertRaises(ProviderError) as ctx:
            self.provider.type_text("a")
        self.assertNotIsInstance(ctx.exception, OutcomeUnknownError)
        self.quartz.CGEventPost.assert_not_called()

    def test_failure_on_the_first_event_stays_a_provider_error(self) -> None:
        from python_computer_use.providers.base import OutcomeUnknownError

        self.quartz.CGEventCreateKeyboardEvent.side_effect = None
        self.quartz.CGEventCreateKeyboardEvent.return_value = None
        with self.assertRaises(ProviderError) as ctx:
            self.provider.press_key("ctrl+s")
        self.assertNotIsInstance(ctx.exception, OutcomeUnknownError)

    def test_find_excludes_zero_size_unless_offscreen_requested(self) -> None:
        self._tree(1)
        m = self.macos
        with m.patch("_ax_rect", lambda _n: m.Rect(0, 0, 0, 0)):
            self.assertEqual(self.provider.find_elements("w1", role="button"), [])
            self.assertEqual(
                len(self.provider.find_elements("w1", role="button", include_offscreen=True)), 1
            )

    # --- audit fixes -----------------------------------------------------------------

    def test_ax_error_codes_match_axerror_h(self) -> None:
        e = self.macos._ax_error
        self.assertEqual(e(-25202), "invalid_ui_element")
        self.assertEqual(e(-25204), "cannot_complete")
        self.assertEqual(e(-25205), "attribute_unsupported")
        self.assertEqual(e(-25206), "action_unsupported")
        self.assertEqual(e(-25211), "api_disabled")
        self.assertEqual(e(-25212), "no_value")
        self.assertEqual(self.macos._AX_ERROR_CANNOT_COMPLETE, -25204)
        self.assertEqual(self.macos._AX_ERROR_INVALID_ELEMENT, -25202)

    def test_invalid_element_on_action_is_not_outcome_unknown(self) -> None:
        with self.assertRaises(ProviderError) as ctx:
            self._press(-25202)
        self.assertNotIsInstance(ctx.exception, OutcomeUnknownError)

    def _children_read(self, *results: tuple[int, Any]) -> None:
        self.ax.AXUIElementCopyAttributeValue.side_effect = list(results)

    def test_children_no_value_is_a_leaf(self) -> None:
        self._children_read((-25212, None))
        self.assertEqual(self.macos._ax_children_checked(object()), ([], True))

    def test_children_timeout_retries_once(self) -> None:
        kid = object()
        self._children_read((-25204, None), (0, [kid]))
        self.assertEqual(self.macos._ax_children_checked(object()), ([kid], True))

    def test_children_failure_is_incomplete(self) -> None:
        self._children_read((-25204, None), (-25204, None))
        self.assertEqual(self.macos._ax_children_checked(object()), ([], False))

    def test_unreadable_subtree_marks_capture_truncated(self) -> None:
        m = self.macos
        root = object()
        truncated = [False]
        with (
            m.patch("_ax_rect", lambda _n: m.Rect(0, 0, 10, 10)),
            m.patch("_ax_children_checked", lambda _n: ([], False)),
        ):
            list(m._walk_ax(root, None, 8, 500, True, truncated, float("inf")))
        self.assertTrue(truncated[0])

    def test_unreadable_subtree_makes_locate_a_search_cap(self) -> None:
        from python_computer_use.providers.base import SearchCapError

        m = self.macos
        with (
            m.patch("_ax_children_checked", lambda _n: ([], False)),
            m.patch("_ax_role", lambda _n: "window"),
            self.assertRaises(SearchCapError),
        ):
            self.provider._locate_walk(object(), _element())

    def test_find_with_partial_results_past_cap_raises(self) -> None:
        from python_computer_use.providers.base import SearchCapError

        self._tree(5)
        with (
            self.macos.patch("_LOCATE_MAX_ELEMENTS", 2),
            self.assertRaises(SearchCapError) as ctx,
        ):
            self.provider.find_elements("w1", role="button", name="OK")
        self.assertIn("found so far", str(ctx.exception))

    def test_get_value_without_axvalue_raises(self) -> None:
        self.provider._window_element = lambda _wid: object()
        self.provider._locate = lambda *_a, **_k: object()
        with (
            self.macos.patch("_ax_value", lambda _n: None),
            self.assertRaises(ProviderError),
        ):
            self.provider.get_value(_element())
        with self.macos.patch("_ax_value", lambda _n: ""):
            self.assertEqual(self.provider.get_value(_element()), "")

    def test_toggle_refuses_non_toggle_controls(self) -> None:
        self.provider._window_element = lambda _wid: object()
        self.provider._locate = lambda *_a, **_k: object()
        with (
            self.macos.patch("_ax_role", lambda _n: "button"),
            self.assertRaises(ProviderError),
        ):
            self.provider.toggle(_element())
        self.ax.AXUIElementPerformAction.assert_not_called()

    def test_integral_float_value_maps_to_checkbox_state(self) -> None:
        with self.macos.patch("_ax_get", lambda _n, _a: (True, 1.0)):
            self.assertEqual(self.macos._ax_value(object()), "1")
        with self.macos.patch("_ax_get", lambda _n, _a: (True, 0.5)):
            self.assertEqual(self.macos._ax_value(object()), "0.5")

    def test_focused_sheet_resolves_to_its_window(self) -> None:
        self._fresh()
        app, sheet, window = object(), object(), object()
        sw = self.provider._system_wide
        self._attrs(
            {
                (id(sw), "AXFocusedApplication"): app,
                (id(app), "AXFocusedWindow"): sheet,
                (id(sheet), "AXRole"): "AXSheet",
                (id(sheet), "AXParent"): window,
                (id(window), "AXRole"): "AXWindow",
            }
        )
        self.assertIs(self.provider._active_window_element(), window)

    def test_move_window_bridge_error_is_provider_error(self) -> None:
        self.provider._window_element = lambda _wid: object()
        self.ax.AXValueCreate.side_effect = TypeError("bad struct")
        with self.assertRaises(ProviderError):
            self.provider.move_window("w1", self.macos.Rect(0, 0, 10, 10))

    def test_move_window_refusal_names_the_ax_error(self) -> None:
        self.provider._window_element = lambda _wid: object()
        self.ax.AXUIElementSetAttributeValue.return_value = -25205
        with self.assertRaises(ProviderError) as ctx:
            self.provider.move_window("w1", self.macos.Rect(0, 0, 10, 10))
        self.assertIn("attribute_unsupported", str(ctx.exception))

    def test_focused_control_has_no_value_for_checkbox(self) -> None:
        m = self.macos
        self.provider._focused_element = lambda: object()
        with (
            m.patch("_ax_role", lambda _n: "checkbox"),
            m.patch("_ax_name", lambda _n, _r=None: "Bold"),
            m.patch("_ax_identifier", lambda _n: ""),
            m.patch("_ax_value", lambda _n: "1"),
        ):
            self.assertNotIn("value", self.provider.focused_control())
        with (
            m.patch("_ax_role", lambda _n: "edit"),
            m.patch("_ax_name", lambda _n, _r=None: ""),
            m.patch("_ax_identifier", lambda _n: ""),
            m.patch("_ax_value", lambda _n: "hello"),
        ):
            self.assertEqual(self.provider.focused_control()["value"], "hello")

    def test_terminal_window_prefers_the_apps_focused_window(self) -> None:
        self._fresh()
        app, first, focused = object(), object(), object()
        self._attrs(
            {(id(app), "AXWindows"): [first, focused], (id(app), "AXFocusedWindow"): focused}
        )
        self.ax.AXUIElementCreateApplication.return_value = app
        seen: list[Any] = []

        def info(win: Any, _active: Any = None) -> Any:
            seen.append(win)
            return self.macos.WindowInfo("w9", "", "", self.macos.Rect(0, 0, 1, 1), False, True)

        self.provider._window_info = info
        with self.macos.patch("ancestor_pids", lambda: [10]):
            self.assertEqual(self.provider.terminal_window_id(), "w9")
        self.assertIs(seen[0], focused)


if __name__ == "__main__":
    unittest.main()
