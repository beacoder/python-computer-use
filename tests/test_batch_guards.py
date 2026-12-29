"""Batch ``when`` guards, capture-skip propagation and ``scroll_until``."""

import json
import unittest
from unittest.mock import patch

from python_computer_use.core.desktop import Desktop
from python_computer_use.core.types import Element, Rect, Screenshot
from python_computer_use.providers.base import WindowNotFoundError
from tests.test_core import FakeProvider

REPLACE = {"role": "button", "name": "Late"}


class LateDialogProvider(FakeProvider):
    """The "Late" button appears after *appear_after* captures."""

    def __init__(self, appear_after: int | None = None) -> None:
        super().__init__()
        self.appear_after = appear_after

    def capture_tree(self, window_id, **kw):
        if self.appear_after is not None and self.capture_count >= self.appear_after:
            self.show_late_btn = True
        return super().capture_tree(window_id, **kw)


class ListProvider(FakeProvider):
    """A virtualized list in w2: only the visible rows exist."""

    def __init__(self, rows: int = 30, visible: int = 5) -> None:
        super().__init__()
        self.rows, self.visible, self.offset = rows, visible, 0
        self.list_rect = Rect(200, 200, 400, 300)

    def capture_tree(self, window_id, **kw):
        cap = super().capture_tree(window_id, **kw)
        if window_id != "w2":
            return cap
        root = next(e for e in cap.elements if e.role == "window")
        lst = Element(
            "",
            "list",
            "Invoices",
            "lst",
            True,
            self.list_rect,
            None,
            "w2",
            ("list", "Invoices", "lst"),
        )
        lst._parent = root
        cap.elements.append(lst)
        for n in range(self.offset, min(self.offset + self.visible, self.rows)):
            name = f"Invoice {n:04d}"
            row = Element(
                "",
                "listitem",
                name,
                "",
                True,
                Rect(200, 200 + 20 * (n - self.offset), 400, 20),
                None,
                "w2",
                ("listitem", name, ""),
            )
            row._parent = lst
            cap.elements.append(row)
        return cap

    def get_children(self, element, limit=None):
        if element.identity != ("list", "Invoices", "lst"):
            return super().get_children(element, limit=limit)
        self.calls.append(("get_children", element.identity))
        return [e for e in self.capture_tree("w2").elements if e.role == "listitem"][:limit]

    def scroll(self, x, y, *, dx=0, dy=0, method="input"):
        super().scroll(x, y, dx=dx, dy=dy, method=method)
        step = 1 if dy < 0 else -1 if dy > 0 else 0
        self.offset = max(0, min(self.rows - self.visible, self.offset + step))

    def screenshot(self, region=None, *, max_width=0, image_format="png", quality=85):
        super().screenshot(region, max_width=max_width, image_format=image_format, quality=quality)
        r = region or Rect(0, 0, 800, 600)
        return Screenshot(f"rows@{self.offset}".encode(), r)


def _setup(provider: FakeProvider):
    provider.w2_active = True
    return provider, Desktop(provider).connect("Excel")


class WhenGuardTests(unittest.TestCase):
    def setUp(self):
        self.provider, self.excel = _setup(LateDialogProvider())

    def clicks(self):
        return [c for c in self.provider.calls if c[0] == "click_element"]

    def test_unmet_guard_skips_the_step_without_failing(self):
        result = self.excel.batch(
            [
                {
                    "action": "click_element",
                    "locator": REPLACE,
                    "when": {"exists": REPLACE, "timeout": 0},
                },
                {"action": "click_element", "locator": {"name": "Save"}},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        skipped = result["results"][0]
        self.assertEqual(skipped["status"], "skipped")
        self.assertEqual(skipped["reason"], "condition_not_met")
        self.assertFalse(skipped["when"]["met"])
        self.assertFalse(skipped["has_side_effects"])
        self.assertEqual(result["completed_steps"], 1)
        self.assertNotIn("recovery_hint", result)
        self.assertEqual(self.clicks(), [("click_element", ("button", "Save", "FileSave"))])

    def test_met_guard_runs_the_step_and_reports_it(self):
        self.provider.show_late_btn = True
        result = self.excel.batch(
            [{"action": "click_element", "locator": REPLACE, "when": {"exists": REPLACE}}]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertTrue(result["results"][0]["when"]["met"])
        self.assertEqual(self.clicks(), [("click_element", ("button", "Late", "lateBtn"))])

    def test_guard_waits_for_ui_that_appears_late(self):
        self.provider.appear_after = self.provider.capture_count + 2
        result = self.excel.batch(
            [
                {
                    "action": "click_element",
                    "locator": REPLACE,
                    "when": {"exists": REPLACE, "timeout": 2},
                }
            ]
        )
        self.assertEqual(result["results"][0]["status"], "success", result)
        self.assertGreater(result["results"][0]["when"]["waited_ms"], 0)

    def test_guard_timeout_is_bounded(self):
        import time

        started = time.monotonic()
        result = self.excel.batch(
            [
                {
                    "action": "click_element",
                    "locator": REPLACE,
                    "when": {"exists": REPLACE, "timeout": 0.3},
                }
            ]
        )
        self.assertEqual(result["results"][0]["status"], "skipped")
        self.assertLess(time.monotonic() - started, 2.0)

    def test_met_guard_does_not_hide_a_real_failure(self):
        self.provider.save_enabled = False
        save = {"role": "button", "name": "Save"}
        result = self.excel.batch(
            [{"action": "click_element", "locator": save, "timeout": 0, "when": {"exists": save}}]
        )
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["results"][0]["error_code"], "disabled")
        self.assertIn("recovery_hint", result)

    def test_ambiguous_guard_counts_as_present(self):
        result = self.excel.batch(
            [
                {
                    "action": "click_element",
                    "locator": {"name": "Save"},
                    "when": {"exists": {"role": "button"}, "timeout": 0},
                }
            ]
        )
        self.assertEqual(result["results"][0]["status"], "success", result)
        self.assertTrue(result["results"][0]["when"]["met"])

    def test_guard_that_cannot_be_evaluated_fails_the_step(self):
        with patch.object(
            self.provider, "capture_tree", side_effect=WindowNotFoundError("window closed")
        ):
            result = self.excel.batch(
                [
                    {
                        "action": "click_element",
                        "locator": REPLACE,
                        "when": {"exists": REPLACE, "timeout": 0},
                    },
                    {"action": "click_element", "locator": {"name": "Save"}},
                ]
            )
        self.assertEqual(result["status"], "failed", result)
        first = result["results"][0]
        self.assertEqual(first["status"], "failed")
        self.assertEqual(first["error_code"], "unknown_window")
        self.assertTrue(first["error"].startswith("when: "))
        self.assertEqual(result["results"][1]["reason"], "previous_step_failed")
        self.assertEqual(first["when"]["met"], None)
        self.assertIn("evaluating its 'when' guard, before its action", result["recovery_hint"])
        self.assertEqual(self.clicks(), [])

    def test_guard_that_keeps_erroring_fails_instead_of_skipping(self):
        from python_computer_use.providers.base import ProviderError

        with patch.object(self.provider, "capture_tree", side_effect=ProviderError("COM gone")):
            result = self.excel.batch(
                [
                    {
                        "action": "click_element",
                        "locator": REPLACE,
                        "when": {"exists": REPLACE, "timeout": 0.2},
                    }
                ]
            )
        step = result["results"][0]
        self.assertEqual(step["status"], "failed", step)
        self.assertEqual(step["error_code"], "provider_error")
        self.assertIn("COM gone", step["error"])

    def test_guard_recovers_from_a_transient_error(self):
        from python_computer_use.providers.base import ProviderError

        real = self.provider.capture_tree
        calls = {"n": 0}

        def flaky(window_id, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ProviderError("hiccup")
            return real(window_id, **kw)

        self.provider.show_late_btn = True
        with patch.object(self.provider, "capture_tree", side_effect=flaky):
            result = self.excel.batch(
                [
                    {
                        "action": "click_element",
                        "locator": REPLACE,
                        "when": {"exists": REPLACE, "timeout": 1},
                    }
                ]
            )
        self.assertEqual(result["results"][0]["status"], "success", result)

    def test_truncated_search_does_not_prove_absence(self):
        self.provider.truncated = True
        result = self.excel.batch(
            [{"action": "click_element", "locator": REPLACE, "when": {"exists": REPLACE}}]
        )
        step = result["results"][0]
        self.assertEqual(step["status"], "failed", step)
        self.assertEqual(step["error_code"], "search_cap")
        self.assertEqual(self.clicks(), [])

    def test_provider_search_cap_fails_at_once(self):
        import time

        from python_computer_use.providers.base import SearchCapError

        started = time.monotonic()
        with patch.object(self.provider, "capture_tree", side_effect=SearchCapError("cap")):
            result = self.excel.batch(
                [
                    {
                        "action": "click_element",
                        "locator": REPLACE,
                        "when": {"exists": REPLACE, "timeout": 5},
                    }
                ]
            )
        step = result["results"][0]
        self.assertEqual(step["error_code"], "search_cap")
        self.assertLess(time.monotonic() - started, 1.0)  # not retried for 5s

    def test_guard_registers_no_snapshot(self):
        before = len(self.excel._state._snapshots)
        self.excel.batch(
            [{"action": "wait_for_stable", "timeout": 0, "when": {"exists": {"name": "Save"}}}]
        )
        self.assertEqual(len(self.excel._state._snapshots), before)

    def test_skipped_capture_skips_its_dependents(self):
        result = self.excel.batch(
            [
                {
                    "action": "click_element",
                    "locator": REPLACE,
                    "when": {"exists": REPLACE, "timeout": 0},
                    "as": "r",
                },
                {"action": "wait_for_hidden", "ref": "$r", "timeout": 0},
                {"action": "click_element", "locator": {"name": "Undo"}, "when": "$r"},
                {"action": "click_element", "locator": {"name": "Save"}},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        statuses = [(r["status"], r.get("reason")) for r in result["results"]]
        self.assertEqual(
            statuses,
            [
                ("skipped", "condition_not_met"),
                ("skipped", "capture_unavailable"),
                ("skipped", "condition_not_met"),
                ("success", None),
            ],
        )
        self.assertIn("step 0", result["results"][1]["detail"])

    def test_optional_failed_capture_skips_its_dependents(self):
        result = self.excel.batch(
            [
                {
                    "action": "click_element",
                    "locator": REPLACE,
                    "timeout": 0,
                    "optional": True,
                    "as": "r",
                },
                {"action": "wait_for_hidden", "ref": "$r"},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["results"][0]["status"], "optional_failed")
        self.assertEqual(result["results"][1]["reason"], "capture_unavailable")

    def test_capture_from_a_failed_check_is_dropped(self):
        step = {
            "action": "click_element",
            "locator": {"name": "Save"},
            "as": "s",
            "verify": "state",
            "expected": "checked",
        }
        follow = [
            {"action": "click_element", "ref": "$s"},
            {"action": "click_element", "locator": {"name": "Undo"}, "when": "$s"},
        ]
        result = self.excel.batch([{**step, "optional": True}, *follow])
        self.assertEqual(
            [(r["status"], r.get("reason")) for r in result["results"]],
            [
                ("optional_failed", None),
                ("skipped", "capture_unavailable"),
                ("skipped", "condition_not_met"),
            ],
        )
        self.assertNotIn("captured", result["results"][0])
        self.assertEqual(len(self.clicks()), 1)  # Save is not clicked twice

        self.provider.calls.clear()
        result = self.excel.batch([step, *follow], on_error="continue")
        second = result["results"][1]
        self.assertEqual(second["status"], "failed")
        self.assertIn("unknown capture '$s'", second["error"])
        self.assertEqual(len(self.clicks()), 1)

    def test_dollar_name_guard_runs_when_captured(self):
        self.provider.show_late_btn = True
        result = self.excel.batch(
            [
                {"action": "click_element", "locator": REPLACE, "as": "r"},
                {"action": "click_element", "locator": {"name": "Undo"}, "when": "$r"},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["results"][1]["when"], {"met": True})

    def test_guard_skips_are_not_counted_as_steps_not_run(self):
        self.provider.save_enabled = False
        result = self.excel.batch(
            [
                {
                    "action": "click_element",
                    "locator": REPLACE,
                    "when": {"exists": REPLACE, "timeout": 0},
                },
                {"action": "click_element", "locator": {"name": "Save"}, "timeout": 0},
                {"action": "click_element", "locator": {"name": "Undo"}},
            ]
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("1 step(s) were not run", result["recovery_hint"])

    def test_when_validation(self):
        cases = [
            ("Replace", "when must be '$name'"),
            (5, "when must be '$name'"),
            ("$nope", "refers to no earlier step's 'as'"),
            ("$1bad", "not a valid $name"),
            ({}, "when needs 'exists'"),
            ({"exists": REPLACE, "timout": 1}, "unknown 'when' key 'timout'"),
            ({"exists": "Replace"}, "when.exists must be an object"),
            ({"exists": {}}, "when.exists needs at least one of"),
            ({"exists": {"label": "x"}}, "unknown locator key 'label'"),
            ({"exists": {"name": 3}}, "when.exists.name must be a string"),
            ({"exists": REPLACE, "timeout": -1}, "when.timeout must be"),
            ({"exists": REPLACE, "timeout": float("nan")}, "when.timeout must be"),
        ]
        for when, message in cases:
            with self.subTest(when=when):
                result = self.excel.batch(
                    [{"action": "click_element", "locator": {"name": "Save"}, "when": when}]
                )
                self.assertEqual(result["results"], [])
                self.assertTrue(
                    any(message in e for e in result["validation_errors"]),
                    result["validation_errors"],
                )
        self.assertEqual(self.clicks(), [])


class ScrollUntilTests(unittest.TestCase):
    def setUp(self):
        self.provider, self.excel = _setup(ListProvider())

    def scrolls(self):
        return [c for c in self.provider.calls if c[0] == "scroll"]

    def test_scrolls_until_the_row_exists_then_captures_it(self):
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "locator": {"role": "listitem", "name": "Invoice 0012"},
                    "settle": 0,
                    "as": "row",
                },
                {"action": "click_element", "ref": "$row"},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        step = result["results"][0]
        self.assertEqual(step["scrolls"], 8)
        self.assertEqual(step["element"]["name"], "Invoice 0012")
        self.assertEqual(step["captured"], "row")
        self.assertFalse(step["has_side_effects"])
        self.assertIn("delivered_to", step)
        # Default: the window's center, dy=-3 (down).
        self.assertEqual(self.scrolls()[0], ("scroll", 600, 450, 0, -3))
        self.assertIn(("click_element", ("listitem", "Invoice 0012", "")), self.provider.calls)

    def test_visible_row_needs_no_scroll_or_focus(self):
        self.provider.w2_active = False
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "locator": {"name": "Invoice 0002"},
                }
            ],
            focus_policy="require",
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["results"][0]["scrolls"], 0)
        self.assertEqual(self.scrolls(), [])

    def test_container_ref_scrolls_at_its_center(self):
        lst = self.excel.find(role="list", name="Invoices")
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "container": lst.element.ref,
                    "locator": {"name": "Invoice 0007"},
                    "dy": -1,
                    "settle": 0,
                }
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.scrolls()[0], ("scroll", 400, 350, 0, -1))

    def test_constant_pixels_alone_are_not_the_end_of_the_list(self):
        # E.g. no screen-recording permission.
        self.provider.screenshot = lambda region=None, **kw: Screenshot(b"blank", region)
        for container in (None, self.excel.find(role="list", name="Invoices").element.ref):
            with self.subTest(container=container):
                self.provider.offset = 0
                step = {
                    "action": "scroll_until",
                    "locator": {"name": "Invoice 0012"},
                    "settle": 0,
                }
                if container:
                    step["container"] = container
                result = self.excel.batch([step])
                self.assertEqual(result["status"], "success", result)
                self.assertEqual(result["results"][0]["scrolls"], 8)

    def test_unreadable_children_fall_back_to_pixels(self):
        from python_computer_use.providers.base import ProviderError

        def broken(element, limit=None):
            raise ProviderError("children unreadable")

        self.provider.get_children = broken
        lst = self.excel.find(role="list", name="Invoices").element.ref
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "container": lst,
                    "locator": {"name": "Invoice 0012"},
                    "settle": 0,
                }
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["results"][0]["scrolls"], 8)

    def test_capped_end_is_not_reported_as_the_end(self):
        self.provider.truncated = True
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "locator": {"name": "Invoice 9999"},
                    "max_scrolls": 50,
                    "settle": 0,
                }
            ]
        )
        step = result["results"][0]
        self.assertEqual(step["error_code"], "search_cap")
        self.assertFalse(step["end_reached"])

    def test_end_of_list_fails_not_found(self):
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "locator": {"name": "Invoice 9999"},
                    "max_scrolls": 50,
                    "settle": 0,
                }
            ]
        )
        step = result["results"][0]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(step["error_code"], "not_found")
        self.assertTrue(step["end_reached"])
        # 25 scrolls to the last page, 2 to see it stopped.
        self.assertEqual(step["scrolls"], 27)
        self.assertFalse(step["has_side_effects"])

    def test_capped_search_is_not_reported_as_not_found(self):
        self.provider.truncated = True
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "locator": {"name": "Invoice 0025"},
                    "max_scrolls": 2,
                    "settle": 0,
                }
            ]
        )
        self.assertEqual(result["results"][0]["error_code"], "search_cap", result)

    def test_max_scrolls_bounds_the_search(self):
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "locator": {"name": "Invoice 0025"},
                    "max_scrolls": 3,
                    "settle": 0,
                }
            ]
        )
        step = result["results"][0]
        self.assertEqual(step["error_code"], "not_found")
        self.assertIn("max_scrolls", step["error"])
        self.assertEqual(len(self.scrolls()), 3)

    def test_timeout_bounds_the_search(self):
        result = self.excel.batch(
            [{"action": "scroll_until", "locator": {"name": "Invoice 0025"}, "timeout": 0}]
        )
        self.assertEqual(result["results"][0]["error_code"], "timeout")
        self.assertEqual(self.scrolls(), [])

    def test_locator_steps_after_scrolling_see_the_new_rows(self):
        result = self.excel.batch(
            [
                {"action": "get_value", "locator": {"name": "Invoice 0001"}},  # fills the cache
                {"action": "scroll_until", "locator": {"name": "Invoice 0012"}, "settle": 0},
                {"action": "click_element", "locator": {"name": "Invoice 0001"}, "timeout": 0},
            ]
        )
        # Row 1 is gone; the stale cache must not resolve it.
        self.assertEqual(result["results"][2]["status"], "failed", result)
        self.assertEqual(result["results"][2]["error_code"], "not_found")
        self.assertNotIn(("click_element", ("listitem", "Invoice 0001", "")), self.provider.calls)

    def test_timeout_message_reports_the_limit_that_applied(self):
        result = self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "locator": {"name": "Invoice 0025"},
                    "timeout": 30,
                    "max_scrolls": 200,
                    "settle": 0.05,
                }
            ],
            step_timeout=0.2,
        )
        step = result["results"][0]
        self.assertEqual(step["error_code"], "timeout", step)
        self.assertNotIn("30", step["error"])
        self.assertGreater(step["scrolls"], 0)
        self.assertIn("view has moved", result["recovery_hint"])

    def test_rect_is_read_after_activation(self):
        # Minimized (-32000 rect) until activated.
        from python_computer_use.core.types import WindowInfo

        provider = self.provider
        provider.w2_active = False
        provider.activate_succeeds_after = 1
        real = provider.get_window_info

        def info(window_id):
            w = real(window_id)
            if window_id == "w2" and not provider.w2_active:
                return WindowInfo(
                    w.window_id, w.title, w.process_name, Rect(-32000, -32000, 160, 28), False, True
                )
            return w

        provider.get_window_info = info
        result = self.excel.batch(
            [{"action": "scroll_until", "locator": {"name": "Invoice 0007"}, "settle": 0}]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertTrue(result["results"][0]["auto_activated"])
        self.assertEqual(self.scrolls()[0][1:3], (600, 450))

    def test_failure_after_scrolling_keeps_the_count_and_warns(self):
        from python_computer_use.providers.base import ProviderError

        real = self.provider.capture_tree

        def failing(window_id, **kw):
            if self.provider.offset >= 2:
                raise ProviderError("boom")
            return real(window_id, **kw)

        self.provider.capture_tree = failing
        result = self.excel.batch(
            [{"action": "scroll_until", "locator": {"name": "Invoice 0020"}, "settle": 0}]
        )
        step = result["results"][0]
        self.assertEqual(step["error_code"], "provider_error")
        self.assertEqual(step["scrolls"], 2)
        self.assertIn("view has moved", result["recovery_hint"])

    def test_dx_alone_scrolls_horizontally(self):
        self.excel.batch(
            [
                {
                    "action": "scroll_until",
                    "locator": {"name": "Invoice 0020"},
                    "dx": 5,
                    "max_scrolls": 1,
                    "settle": 0,
                }
            ]
        )
        self.assertEqual(self.scrolls()[0][3:], (5, 0))
        bad = self.excel.batch([{"action": "scroll_until", "locator": {"name": "x"}, "dx": 0}])
        self.assertTrue(any("non-zero" in e for e in bad["validation_errors"]))

    def test_ambiguous_locator_fails_without_scrolling(self):
        result = self.excel.batch([{"action": "scroll_until", "locator": {"role": "listitem"}}])
        self.assertEqual(result["results"][0]["error_code"], "ambiguous")
        self.assertEqual(self.scrolls(), [])

    def test_focus_policy_require_fails_before_scrolling(self):
        self.provider.w2_active = False
        result = self.excel.batch(
            [{"action": "scroll_until", "locator": {"name": "Invoice 0020"}}],
            focus_policy="require",
        )
        step = result["results"][0]
        self.assertEqual(step["error_code"], "not_foreground")
        self.assertFalse(step["has_side_effects"])
        self.assertEqual(self.scrolls(), [])

    def test_container_from_a_skipped_step_skips_the_search(self):
        result = self.excel.batch(
            [
                {
                    "action": "wait_for_element",
                    "role": "list",
                    "when": {"exists": {"name": "Nope"}, "timeout": 0},
                    "as": "lst",
                },
                {"action": "scroll_until", "container": "$lst", "locator": {"name": "X"}},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["results"][1]["reason"], "capture_unavailable")

    def test_scroll_until_validation(self):
        cases = [
            ({}, "requires 'locator'"),
            ({"locator": {"name": "x"}, "dy": 0}, "non-zero 'dx' or 'dy'"),
            ({"locator": {"name": "x"}, "max_scrolls": 0}, "max_scrolls must be"),
            ({"locator": {"name": "x"}, "container": ""}, "container must be"),
            ({"locator": {"name": "x"}, "container": "$nope"}, "refers to no earlier step"),
            ({"locator": {"name": "x"}, "ref": "e1"}, "unknown key 'ref'"),
        ]
        for extra, message in cases:
            with self.subTest(extra=extra):
                result = self.excel.batch([{"action": "scroll_until", **extra}])
                self.assertTrue(
                    any(message in e for e in result["validation_errors"]),
                    result["validation_errors"],
                )
        self.assertEqual(self.scrolls(), [])


class VerifyFocusTests(unittest.TestCase):
    TITLE = {"automation_id": "edtTitle"}

    def setUp(self):
        self.provider, self.excel = _setup(FakeProvider())

    def typed(self):
        return [c for c in self.provider.calls if c[0] == "type_text"]

    def test_passes_when_focus_is_on_the_field(self):
        result = self.excel.batch(
            [
                {"action": "click_element", "locator": self.TITLE, "as": "t"},
                {"action": "verify_focus", "ref": "$t"},
                {"action": "verify_focus", "locator": self.TITLE},
                {"action": "type_text", "text": "Q3"},
            ]
        )
        self.assertEqual(result["status"], "success", result)
        self.assertTrue(result["results"][1]["verified"])
        self.assertFalse(result["results"][1]["has_side_effects"])
        self.assertEqual(self.typed(), [("type_text", "Q3")])

    def test_wrong_focus_stops_the_batch_before_typing(self):
        self.provider.focused = {"role": "button", "name": "Send", "automation_id": "send"}
        result = self.excel.batch(
            [
                {"action": "verify_focus", "locator": self.TITLE},
                {"action": "type_text", "text": "Q3"},
            ]
        )
        step = result["results"][0]
        self.assertEqual(step["status"], "verification_failed", result)
        self.assertFalse(step["verified"])
        self.assertIn("Send", str(step["actual"]))
        self.assertEqual(result["results"][1]["reason"], "previous_step_failed")
        self.assertEqual(self.typed(), [])
        self.assertIn("step 0 check failed; checks change nothing", result["recovery_hint"])

    def test_unreadable_target_reports_its_error_code(self):
        ref = self.excel.find(automation_id="edtTitle").element.ref
        self.provider.tree["w2"] = [
            e for e in self.provider.tree["w2"] if e.automation_id != "edtTitle"
        ]
        result = self.excel.batch([{"action": "verify_focus", "ref": ref}])
        self.assertEqual(result["results"][0]["error_code"], "stale_ref", result)
        self.assertIn("check failed (stale_ref)", result["recovery_hint"])

    def test_unknown_focus_fails(self):
        self.provider.focused = None  # the provider cannot tell
        result = self.excel.batch([{"action": "verify_focus", "locator": self.TITLE}])
        self.assertEqual(result["results"][0]["status"], "verification_failed", result)

    def test_validation(self):
        for extra, message in [
            ({}, "requires 'ref' or 'locator'"),
            ({"locator": self.TITLE, "expected": "x"}, "unknown key 'expected'"),
            ({"locator": self.TITLE, "verify": "focus"}, "'verify' is not supported"),
        ]:
            with self.subTest(extra=extra):
                result = self.excel.batch([{"action": "verify_focus", **extra}])
                self.assertTrue(
                    any(message in e for e in result["validation_errors"]),
                    result["validation_errors"],
                )


class VerifyFocusOptionRemovedTests(unittest.TestCase):
    def test_library_rejects_the_option(self):
        _, excel = _setup(FakeProvider())
        with self.assertRaises(TypeError):
            excel.batch([{"action": "keypress", "key": "a"}], verify_focus=False)

    def test_mcp_schema_no_longer_has_it(self):
        import asyncio

        from python_computer_use.mcp import server as mcp_server

        tools = {t.name: t for t in asyncio.run(mcp_server.build_server().list_tools())}
        props = tools["batch"].input_schema["properties"]
        self.assertNotIn("verify_focus", props)

    def test_mcp_null_focus_policy_means_activate(self):
        import asyncio

        from python_computer_use.mcp import server as mcp_server

        provider, _ = _setup(FakeProvider())
        provider.w2_active = False
        provider.activate_succeeds_after = 1
        saved, mcp_server._desktop = mcp_server._desktop, Desktop(provider)
        try:
            result = asyncio.run(
                mcp_server.build_server().call_tool(
                    "batch",
                    {
                        "window_id": "w2",
                        "steps": [{"action": "keypress", "key": "a"}],
                        "focus_policy": None,
                    },
                )
            )
        finally:
            mcp_server._desktop = saved
        self.assertIn(("activate", "w2"), provider.calls)
        self.assertEqual(json.loads(result.content[0].text)["status"], "success")


class McpGuardTests(unittest.TestCase):
    def test_batch_tool_reports_guard_skips(self):
        import asyncio

        from python_computer_use.mcp import server as mcp_server

        saved = mcp_server._desktop
        provider = ListProvider()
        provider.w2_active = True
        mcp_server._desktop = Desktop(provider)
        try:
            srv = mcp_server.build_server()
            result = asyncio.run(
                srv.call_tool(
                    "batch",
                    {
                        "window_id": "w2",
                        "steps": [
                            {
                                "action": "click_element",
                                "locator": REPLACE,
                                "when": {"exists": REPLACE, "timeout": 0},
                            },
                            {
                                "action": "scroll_until",
                                "locator": {"name": "Invoice 0006"},
                                "settle": 0,
                            },
                        ],
                    },
                )
            )
        finally:
            mcp_server._desktop = saved
        payload = json.loads(result.content[0].text)
        self.assertEqual(payload["status"], "success", payload)
        self.assertEqual(payload["results"][0]["reason"], "condition_not_met")
        self.assertEqual(payload["results"][1]["scrolls"], 2)


if __name__ == "__main__":
    unittest.main()
