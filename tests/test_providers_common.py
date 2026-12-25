"""The code shared by the Windows and macOS providers (providers/_common.py)."""

from __future__ import annotations

import io
import sys
import types
import unittest
from typing import Any
from unittest.mock import patch

from PIL import Image

import python_computer_use.providers._common as common
from python_computer_use.core.types import Element, Point, Rect, TreeCapture, WindowInfo
from python_computer_use.providers.base import (
    AmbiguousElementError,
    ElementNotFoundError,
    OutcomeUnknownError,
    ProviderError,
    SearchCapError,
)


def _el(rid: tuple[int, ...] = (1,), window_id: str = "w1") -> Element:
    return Element(
        ref="e1",
        role="button",
        name="OK",
        automation_id="",
        enabled=True,
        rect=Rect(0, 0, 10, 10),
        parent_ref=None,
        window_id=window_id,
        identity=("button", "OK", ""),
        runtime_id=rid,
    )


class _Provider(common.SharedProvider):
    """Minimal concrete provider: records what the shared code asks of it."""

    def __init__(self) -> None:
        super().__init__()
        self.alive = True
        self.under = True
        self.found: Any = "walked"
        self.searches = 0
        self.calls: list[tuple] = []

    def _node_alive(self, node: Any, element: Element) -> bool:
        return self.alive

    def _under_root(self, node: Any, root: Any) -> bool:
        return self.under

    def _locate_uncached(self, root: Any, element: Element) -> Any:
        self.searches += 1
        if isinstance(self.found, Exception):
            raise self.found
        return self.found

    def click(self, x: int, y: int, *, button: str = "left", method: str = "input") -> None:
        self.calls.append(("click", x, y, button, method))

    def press_key(self, key: str) -> None:
        self.calls.append(("press_key", key))

    # Unused abstract members.
    platform_name = "test"  # type: ignore[assignment]

    def list_windows(self) -> list[WindowInfo]:
        return []

    def get_active_window(self) -> WindowInfo | None:
        return None

    def get_window_info(self, window_id: str) -> WindowInfo:
        raise NotImplementedError

    def activate_window(self, window_id: str) -> None: ...

    def capture_tree(self, window_id: str, **_kw: Any) -> TreeCapture:
        return TreeCapture(elements=[])

    def click_element(self, element: Element) -> None: ...

    def set_value(self, element: Element, value: str) -> None: ...

    def get_value(self, element: Element) -> str:
        return ""

    def toggle(self, element: Element) -> None: ...

    def select(self, element: Element) -> None: ...

    def expand(self, element: Element) -> None: ...

    def collapse(self, element: Element) -> None: ...

    def get_children(self, element: Element, limit: int | None = None) -> list[Element]:
        return []

    def screenshot(self, region: Rect | None = None, **_kw: Any) -> Any: ...

    def double_click(self, x: int, y: int, *, method: str = "input") -> None: ...

    def drag(self, start: Point, end: Point, *, button: str = "left", method: str = "input"): ...

    def type_text(self, text: str) -> str:
        return text

    def scroll(self, x: int, y: int, *, dx: int = 0, dy: int = 0, method: str = "input"): ...


class HelperTests(unittest.TestCase):
    def test_uses_messages(self) -> None:
        self.assertFalse(common.uses_messages("input"))
        self.assertTrue(common.uses_messages("message"))
        with self.assertRaises(ProviderError):
            common.uses_messages("bogus")

    def test_normalize_newlines(self) -> None:
        self.assertEqual(common.normalize_newlines("a\r\nb\rc\nd"), "a\nb\nc\nd")

    def test_identity(self) -> None:
        self.assertEqual(common.identity("edit", "Name", "aid"), ("edit", "Name", "aid"))

    def test_drag_points_are_capped_and_exclude_the_ends(self) -> None:
        self.assertEqual(
            common.drag_points(Point(0, 0), Point(4, 2)), [Point(1, 0), Point(2, 1), Point(3, 1)]
        )
        long = common.drag_points(Point(0, 0), Point(1000, 0))
        self.assertEqual(len(long), common.DRAG_MAX_STEPS - 1)
        self.assertEqual(common.drag_points(Point(5, 5), Point(5, 5)), [])

    def test_process_name_and_ancestors(self) -> None:
        import os

        import psutil

        self.assertEqual(common.process_name(os.getpid()), psutil.Process().name())
        with patch("psutil.Process", side_effect=psutil.NoSuchProcess(1)):
            self.assertEqual(common.process_name(1), "")
            self.assertEqual(common.ancestor_pids(), [])
        pids = common.ancestor_pids()
        self.assertEqual(pids[0], os.getpid())
        self.assertLessEqual(len(pids), common.ANCESTOR_LIMIT)
        self.assertEqual(len(pids), len(set(pids)))

    def test_ancestors_without_psutil(self) -> None:
        with patch.dict(sys.modules, {"psutil": None}):
            self.assertEqual(common.ancestor_pids(), [])
            self.assertEqual(common.process_name(1), "")


class TypeLinesTests(unittest.TestCase):
    def _type(self, text: str, values: list[str] | None = None) -> tuple[str, list[str]]:
        events: list[str] = []
        reads = iter(values or [])

        def focused() -> dict[str, Any] | None:
            value = next(reads, None)
            return None if value is None else {"value": value}

        with patch("time.sleep"):
            typed = common.type_lines(
                text,
                press_enter=lambda: events.append("<enter>"),
                type_line=events.append,
                focused_control=focused,
            )
        return typed, events

    def test_lines_are_joined_with_enter(self) -> None:
        typed, events = self._type("a\r\nb\rc")
        self.assertEqual(typed, "a\nb\nc")
        self.assertEqual(events, ["a", "<enter>", "b", "<enter>", "c"])

    def test_auto_inserted_list_marker_is_not_typed_twice(self) -> None:
        typed, events = self._type("- one\n- two", values=["- one\n- "])
        self.assertEqual(typed, "- one\ntwo")
        self.assertEqual(events[-1], "two")

    def test_marker_kept_when_editor_did_not_continue_the_list(self) -> None:
        typed, _events = self._type("- one\n- two", values=["- one\n"])
        self.assertEqual(typed, "- one\n- two")

    def test_marker_kept_without_a_readable_value(self) -> None:
        typed, _events = self._type("1. one\n2. two")
        self.assertEqual(typed, "1. one\n2. two")

    def _failing(self, fail_on: str):
        events: list[str] = []

        def type_line(line: str) -> None:
            if line == fail_on:
                raise ProviderError("SendInput sent 0/4")
            events.append(line)

        with patch("time.sleep"):
            common.type_lines(
                "a\nb",
                press_enter=lambda: events.append("<enter>"),
                type_line=type_line,
                focused_control=lambda: None,
            )

    def test_failure_before_anything_was_sent_stays_a_provider_error(self) -> None:
        with self.assertRaises(ProviderError) as ctx:
            self._failing("a")
        self.assertNotIsInstance(ctx.exception, OutcomeUnknownError)

    def test_failure_after_a_line_was_sent_is_outcome_unknown(self) -> None:
        with self.assertRaises(OutcomeUnknownError):
            self._failing("b")


class SendInOrderTests(unittest.TestCase):
    def _fail(self) -> None:
        raise ProviderError("boom")

    def test_first_send_failing_is_a_provider_error(self) -> None:
        with self.assertRaises(ProviderError) as ctx:
            common.send_in_order([self._fail, lambda: None])
        self.assertNotIsInstance(ctx.exception, OutcomeUnknownError)

    def test_later_send_failing_is_outcome_unknown(self) -> None:
        sent: list[int] = []
        with self.assertRaises(OutcomeUnknownError):
            common.send_in_order([lambda: sent.append(1), self._fail])
        self.assertEqual(sent, [1])

    def test_outcome_unknown_passes_through(self) -> None:
        def unknown() -> None:
            raise OutcomeUnknownError("partial")

        with self.assertRaises(OutcomeUnknownError):
            common.send_in_order([unknown])


class ScreenshotTests(unittest.TestCase):
    def _shot(self, size: tuple[int, int], region: Rect | None = None, **kw: Any) -> Any:
        mon = {"left": -10, "top": 0, "width": 100, "height": 50}

        class FakeMSS:
            monitors = [mon]

            def __enter__(self) -> FakeMSS:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def grab(self, _m: Any) -> Any:
                img = Image.new("RGBA", size, (10, 20, 30, 255))
                return types.SimpleNamespace(size=img.size, bgra=img.tobytes())

        args = {"max_width": 0, "image_format": "png", "quality": 85} | kw
        with patch.dict(sys.modules, {"mss": types.SimpleNamespace(MSS=FakeMSS)}):
            return common.capture_screenshot(region, **args)

    def test_full_desktop_rect_is_the_grabbed_monitor(self) -> None:
        shot = self._shot((100, 50))
        self.assertEqual(
            (shot.rect, shot.scale, shot.mime_type), (Rect(-10, 0, 100, 50), 1.0, "image/png")
        )
        self.assertEqual(Image.open(io.BytesIO(shot.png_bytes)).size, (100, 50))

    def test_region_and_downscale(self) -> None:
        shot = self._shot((80, 40), region=Rect(5, 5, 80, 40), max_width=40)
        self.assertEqual((shot.rect, shot.scale), (Rect(5, 5, 80, 40), 0.5))
        self.assertEqual(Image.open(io.BytesIO(shot.png_bytes)).size, (40, 20))

    def test_no_upscale(self) -> None:
        self.assertEqual(self._shot((100, 50), max_width=500).scale, 1.0)

    def test_scale_from_image_for_retina(self) -> None:
        # rect in points (100x50), image in pixels (200x100)
        self.assertEqual(self._shot((200, 100), scale_from_image=True).scale, 2.0)
        shot = self._shot((200, 100), scale_from_image=True, max_width=50)
        self.assertEqual(shot.scale, 0.5)

    def test_without_scale_from_image_the_unit_is_shared(self) -> None:
        self.assertEqual(self._shot((200, 100)).scale, 1.0)

    def test_jpeg(self) -> None:
        for fmt in ("jpeg", "JPG"):
            shot = self._shot((100, 50), image_format=fmt, quality=50)
            self.assertEqual(shot.mime_type, "image/jpeg")
            self.assertEqual(Image.open(io.BytesIO(shot.png_bytes)).format, "JPEG")

    def test_bad_arguments(self) -> None:
        for kw in ({"image_format": "gif"}, {"quality": 0}, {"quality": 101}, {"max_width": -1}):
            with self.assertRaises(ProviderError, msg=str(kw)):
                self._shot((10, 10), **kw)


class LocateResultTests(unittest.TestCase):
    def test_single_match(self) -> None:
        node = object()
        self.assertIs(common.locate_result([node], False, _el(), max_elements=10), node)
        self.assertIs(common.locate_result([node], True, _el(), max_elements=10), node)

    def test_ambiguous(self) -> None:
        with self.assertRaises(AmbiguousElementError) as ctx:
            common.locate_result([1, 2], False, _el(), max_elements=10)
        self.assertIn("original RuntimeId;", str(ctx.exception))
        with self.assertRaises(AmbiguousElementError) as ctx:
            common.locate_result([1, 2], False, _el(), max_elements=10, original="identity")
        self.assertIn("original identity;", str(ctx.exception))

    def test_capped_miss_is_search_cap(self) -> None:
        with self.assertRaises(SearchCapError) as ctx:
            common.locate_result([], True, _el(), max_elements=7)
        self.assertIn("7 nodes", str(ctx.exception))

    def test_miss(self) -> None:
        with self.assertRaises(ElementNotFoundError) as ctx:
            common.locate_result([], False, _el(), max_elements=10)
        self.assertNotIsInstance(ctx.exception, SearchCapError)
        self.assertIn("no longer in tree", str(ctx.exception))


class SharedProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.p = _Provider()

    def test_cache_is_a_bounded_lru(self) -> None:
        with patch.object(common, "NODE_CACHE_MAX", 2):
            for rid in ((1,), (2,), (3,)):
                self.p._cache_node(f"n{rid[0]}", _el(rid))
        self.assertEqual(list(self.p._node_cache.values()), ["n2", "n3"])

    def test_elements_without_runtime_id_are_not_cached(self) -> None:
        self.p._cache_node("n", _el(()))
        self.assertEqual(len(self.p._node_cache), 0)

    def test_cache_hit_skips_the_search(self) -> None:
        self.p._cache_node("cached", _el())
        self.assertEqual(self.p._locate("root", _el()), "cached")
        self.assertEqual(self.p.searches, 0)

    def test_dead_cached_node_is_searched_and_replaced(self) -> None:
        self.p._cache_node("cached", _el())
        self.p.alive = False
        self.assertEqual(self.p._locate("root", _el()), "walked")
        self.assertEqual(self.p._node_cache[("w1", (1,))], "walked")

    def test_actions_need_the_node_under_the_root(self) -> None:
        self.p._cache_node("cached", _el())
        self.p.under = False
        self.assertEqual(self.p._locate("root", _el()), "cached")  # reads don't check
        self.assertEqual(self.p._locate("root", _el(), for_action=True), "walked")

    def test_failed_search_drops_the_stale_entry(self) -> None:
        self.p._cache_node("cached", _el())
        self.p.alive = False
        self.p.found = ElementNotFoundError("gone")
        with self.assertRaises(ElementNotFoundError):
            self.p._locate("root", _el())
        self.assertNotIn(("w1", (1,)), self.p._node_cache)

    def test_drop_window(self) -> None:
        self.p._cache_node("a", _el((1,), "w1"))
        self.p._cache_node("b", _el((1,), "w2"))
        self.p._names.update(w1="App", w2="Other")
        self.p._drop_window("w1")
        self.assertEqual(list(self.p._node_cache), [("w2", (1,))])
        self.assertEqual(self.p._names, {"w2": "Other"})

    def test_collect_tree_links_parents_and_skips_unreadable(self) -> None:
        root, dead, child, orphan = object(), object(), object(), object()
        a, b, c = _el((1,)), _el((2,)), _el((3,))
        elements = self.p._collect_tree(
            [(root, None, a), (dead, root, None), (child, root, b), (orphan, dead, c)]
        )
        self.assertEqual(elements, [a, b, c])
        self.assertIs(b._parent, a)
        self.assertIsNone(c._parent)  # its parent was skipped
        self.assertEqual(len(self.p._node_cache), 3)

    def test_process_name_is_looked_up_once_unless_empty(self) -> None:
        lookups: list[int] = []

        def lookup(pid: int) -> str:
            lookups.append(pid)
            return "" if len(lookups) == 1 else "App"

        self.assertEqual(self.p._process_name_for("w1", 5, lookup), "")
        self.assertEqual(self.p._process_name_for("w1", 5, lookup), "App")
        self.assertEqual(self.p._process_name_for("w1", 5, lookup), "App")
        self.assertEqual(lookups, [5, 5])

    def test_right_click_and_hotkey(self) -> None:
        self.p.right_click(3, 4, method="message")
        self.p.hotkey("ctrl", "shift", "s")
        self.assertEqual(
            self.p.calls, [("click", 3, 4, "right", "message"), ("press_key", "ctrl+shift+s")]
        )
        with self.assertRaises(ProviderError):
            self.p.hotkey()


if __name__ == "__main__":
    unittest.main()
