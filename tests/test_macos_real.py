"""macOS provider against the REAL PyObjC frameworks (macOS only).

tests/test_macos_provider.py checks the logic with fake modules; this file
checks the facts those fakes assume: every framework symbol the provider uses
exists, the literal AXError / CGEventFlags values match the headers, and the
CGEvent / AXValue calls accept the arguments the provider passes. Nothing here
needs Accessibility permission, and no event is ever posted (CGEventPost is
replaced by a recorder), so it runs on a CI runner.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

HAS_PYOBJC = sys.platform == "darwin" and all(
    importlib.util.find_spec(m) is not None
    for m in ("AppKit", "ApplicationServices", "CoreFoundation", "Quartz")
)
_PACKAGE_DIR = Path(__file__).resolve().parent.parent / "python_computer_use/providers/macos"


@unittest.skipUnless(HAS_PYOBJC, "requires macOS with PyObjC")
class MacOSRealFrameworkTests(unittest.TestCase):
    macos: Any
    AX: Any
    Quartz: Any

    @classmethod
    def setUpClass(cls) -> None:
        import ApplicationServices  # type: ignore[import-not-found]
        import Quartz  # type: ignore[import-not-found]

        from tests._macos_modules import load_real

        cls.macos, cls.AX, cls.Quartz = load_real(), ApplicationServices, Quartz

    def _provider(self) -> Any:
        # No __init__: that checks Accessibility permission, which CI lacks.
        from python_computer_use.providers._common import SharedProvider

        provider = self.macos.MacOSProvider.__new__(self.macos.MacOSProvider)
        SharedProvider.__init__(provider)
        return provider

    def _record_events(self) -> list[Any]:
        posted: list[Any] = []
        p = patch.object(self.Quartz, "CGEventPost", lambda _tap, event: posted.append(event))
        p.start()
        self.addCleanup(p.stop)
        return posted

    # --- symbols and constants ------------------------------------------------

    def test_every_framework_symbol_used_exists(self) -> None:
        import AppKit  # type: ignore[import-not-found]
        import CoreFoundation  # type: ignore[import-not-found]

        modules = {
            "AX": self.AX,
            "Quartz": self.Quartz,
            "AppKit": AppKit,
            "CoreFoundation": CoreFoundation,
        }
        source = "".join(f.read_text() for f in sorted(_PACKAGE_DIR.glob("*.py")))
        used = set(re.findall(r"\b(AX|Quartz|AppKit|CoreFoundation)\.([A-Za-z_]\w*)", source))
        self.assertGreater(len(used), 40, "symbol scan found too little; regex broken?")
        missing = sorted(f"{mod}.{name}" for mod, name in used if not hasattr(modules[mod], name))
        self.assertEqual(missing, [])

    def test_ax_error_literals_match_headers(self) -> None:
        m, ax = self.macos, self.AX
        self.assertEqual(m._AX_ERROR_INVALID_ELEMENT, ax.kAXErrorInvalidUIElement)
        self.assertEqual(m._AX_ERROR_CANNOT_COMPLETE, ax.kAXErrorCannotComplete)
        self.assertEqual(m._AX_ERROR_ATTRIBUTE_UNSUPPORTED, ax.kAXErrorAttributeUnsupported)
        self.assertEqual(m._AX_ERROR_API_DISABLED, ax.kAXErrorAPIDisabled)
        self.assertEqual(m._AX_ERROR_NO_VALUE, ax.kAXErrorNoValue)
        for header_name, label in (
            ("kAXErrorFailure", "failure"),
            ("kAXErrorIllegalArgument", "illegal_argument"),
            ("kAXErrorInvalidUIElement", "invalid_ui_element"),
            ("kAXErrorCannotComplete", "cannot_complete"),
            ("kAXErrorAttributeUnsupported", "attribute_unsupported"),
            ("kAXErrorActionUnsupported", "action_unsupported"),
            ("kAXErrorNotImplemented", "not_implemented"),
            ("kAXErrorAPIDisabled", "api_disabled"),
            ("kAXErrorNoValue", "no_value"),
            ("kAXErrorNotEnoughPrecision", "not_enough_precision"),
        ):
            self.assertEqual(m._ax_error(getattr(ax, header_name)), label, header_name)

    def test_event_flag_literals_match_headers(self) -> None:
        m, q = self.macos, self.Quartz
        self.assertEqual(m._FLAG_SHIFT, q.kCGEventFlagMaskShift)
        self.assertEqual(m._FLAG_CONTROL, q.kCGEventFlagMaskControl)
        self.assertEqual(m._FLAG_ALTERNATE, q.kCGEventFlagMaskAlternate)
        self.assertEqual(m._FLAG_COMMAND, q.kCGEventFlagMaskCommand)
        self.assertEqual(m._FLAG_NUMERIC_PAD, q.kCGEventFlagMaskNumericPad)
        self.assertEqual(m._FLAG_SECONDARY_FN, q.kCGEventFlagMaskSecondaryFn)

    # --- call shapes ------------------------------------------------------------

    def test_axvalue_point_and_size_round_trip(self) -> None:
        ax, q, m = self.AX, self.Quartz, self.macos
        point = ax.AXValueCreate(ax.kAXValueCGPointType, q.CGPointMake(-12.0, 34.5))
        size = ax.AXValueCreate(ax.kAXValueCGSizeType, q.CGSizeMake(640.0, 480.0))
        self.assertEqual(m._ax_point(point), (-12.0, 34.5))
        self.assertEqual(m._ax_size(size), (640.0, 480.0))

    def test_press_key_builds_events_with_flags(self) -> None:
        q = self.Quartz
        posted = self._record_events()
        self._provider().press_key("cmd+shift+left")
        self.assertEqual(len(posted), 6)  # cmd, shift down; left down/up; shift, cmd up
        left_down = posted[2]
        self.assertEqual(q.CGEventGetIntegerValueField(left_down, q.kCGKeyboardEventKeycode), 123)
        flags = q.CGEventGetFlags(left_down)
        for mask in (
            q.kCGEventFlagMaskCommand,
            q.kCGEventFlagMaskShift,
            q.kCGEventFlagMaskNumericPad,
            q.kCGEventFlagMaskSecondaryFn,
        ):
            self.assertTrue(flags & mask, hex(mask))
        last_up = posted[-1]
        self.assertFalse(q.CGEventGetFlags(last_up) & q.kCGEventFlagMaskCommand)

    def test_type_text_sends_emoji_as_one_surrogate_pair(self) -> None:
        q = self.Quartz
        posted = self._record_events()
        self._provider().type_text("a\U0001f600")
        self.assertEqual(len(posted), 4)
        length, text = q.CGEventKeyboardGetUnicodeString(posted[2], 4, None, None)
        self.assertEqual((length, text), (2, "\U0001f600"))

    def test_scroll_wheel_event_axes(self) -> None:
        q = self.Quartz
        posted = self._record_events()
        self._provider().scroll(10, 10, dx=3, dy=-2)
        vertical, horizontal = posted[1], posted[2]  # posted[0] is the move
        self.assertEqual(
            q.CGEventGetIntegerValueField(vertical, q.kCGScrollWheelEventDeltaAxis1), -2
        )
        # Positive dx means "right"; CGEvent's horizontal axis is positive = left.
        self.assertEqual(
            q.CGEventGetIntegerValueField(horizontal, q.kCGScrollWheelEventDeltaAxis2), -3
        )

    def test_middle_click_events(self) -> None:
        q = self.Quartz
        posted = self._record_events()
        self._provider().click(5, 6, button="middle")
        kinds = [q.CGEventGetType(e) for e in posted]
        self.assertEqual(
            kinds, [q.kCGEventMouseMoved, q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp]
        )
        self.assertEqual(q.CGEventGetIntegerValueField(posted[1], q.kCGMouseEventButtonNumber), 2)
        location = q.CGEventGetLocation(posted[1])
        self.assertEqual((location.x, location.y), (5.0, 6.0))

    def test_double_click_click_states(self) -> None:
        q = self.Quartz
        posted = self._record_events()
        self._provider().double_click(1, 1)
        states = [q.CGEventGetIntegerValueField(e, q.kCGMouseEventClickState) for e in posted[1:]]
        self.assertEqual(states, [1, 1, 2, 2])

    # --- system queries that need no permission ------------------------------------

    def test_monitors_from_coregraphics(self) -> None:
        monitors = self.macos._cg_monitors()
        if not monitors:
            self.skipTest("runner has no active display")
        self.assertEqual(sum(m.is_primary for m in monitors), 1)
        primary = next(m for m in monitors if m.is_primary)
        self.assertEqual((primary.rect.left, primary.rect.top), (0, 0))
        self.assertTrue(all(m.rect.width > 0 and m.rect.height > 0 for m in monitors))

    def test_window_owner_pids_query(self) -> None:
        pids = self.macos._window_owner_pids()
        self.assertIsInstance(pids, list)
        self.assertTrue(all(isinstance(p, int) and p > 0 for p in pids))

    def test_provider_refuses_cleanly_without_permission(self) -> None:
        from python_computer_use.providers.base import ProviderUnavailableError

        if self.AX.AXIsProcessTrusted():
            self.skipTest("this host granted Accessibility permission")
        with self.assertRaises(ProviderUnavailableError):
            self.macos.MacOSProvider()


if __name__ == "__main__":
    unittest.main()
