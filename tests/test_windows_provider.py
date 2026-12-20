from __future__ import annotations

import atexit
import contextlib
import os
import platform
import shutil
import subprocess
import tempfile
import time
import unittest

from python_computer_use.core.types import Rect
from python_computer_use.providers.base import ProviderError

IS_WINDOWS = platform.system() == "Windows"

# Safety net for hard-killed runs (Ctrl-C, `timeout`): addCleanup never
# executes then, so a module-level atexit sweep removes any temp dirs the
# tests created. Normal runs remove them in _remove_tmpdir first.
_PENDING_TMPDIRS: list[str] = []


def _sweep_tmpdirs() -> None:
    for d in _PENDING_TMPDIRS:
        _kill_by_path(os.path.join(d, "cu-smoke-test.txt"))
        shutil.rmtree(d, ignore_errors=True)
    _PENDING_TMPDIRS.clear()


atexit.register(_sweep_tmpdirs)
# NB: on Windows, SIGTERM maps to TerminateProcess, which kills the process
# without running any Python handler — so a signal-based cleanup is impossible
# for hard kills. The atexit net covers normal exit and Ctrl-C (KeyboardInterrupt
# unwinds and atexit still runs). A hard-killed run (e.g. `timeout`) will leak
# its Notepad/temp dir; re-run the suite or delete cu-smoke-* manually.


def _kill_by_path(path: str) -> None:
    """Kill any Notepad process whose command line references *path*.

    The packaged (UWP) Notepad does not put the path in its command line
    verbatim: it passes ``/SESSION:<base64>`` where the payload is a short
    binary header followed by the path encoded as UTF-16LE. Decoding the
    whole payload as text therefore fails, and matching only the raw path
    misses the real app process. Search the decoded bytes for the UTF-16LE
    encoding of the path instead.
    """
    needle = path.encode("utf-16-le")
    with contextlib.suppress(Exception):
        import base64

        import psutil

        for _ in range(10):
            found = False
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                name = (proc.info["name"] or "").lower()
                if "notepad" not in name:
                    continue
                args = proc.info["cmdline"] or []
                cmdline = " ".join(args)
                # Normalize separators: psutil may report the path with
                # backslashes while *path* uses forward slashes.
                matched = path in cmdline or path.replace("/", "\\") in cmdline
                if not matched:
                    for arg in args:
                        if not arg.startswith("/SESSION:"):
                            continue
                        with contextlib.suppress(Exception):
                            # Strip whitespace: long /SESSION payloads can be
                            # line-wrapped in the command line.
                            payload = "".join(arg[len("/SESSION:") :].split())
                            if needle in base64.b64decode(payload):
                                matched = True
                                break
                if matched:
                    found = True
                    with contextlib.suppress(Exception):
                        proc.kill()
            if not found:
                break
            time.sleep(0.3)


try:
    import comtypes  # noqa: F401

    HAS_COMTYPES = True
except ImportError:
    HAS_COMTYPES = False


@unittest.skipUnless(IS_WINDOWS and HAS_COMTYPES, "requires a Windows desktop with comtypes")
class WindowsProviderSmokeTests(unittest.TestCase):
    """End-to-end smoke tests against a real Notepad window."""

    TITLE = "cu-smoke-test"

    def setUp(self):
        from python_computer_use.core.desktop import Desktop
        from python_computer_use.providers.windows import WindowsProvider

        self._tmpdir = tempfile.mkdtemp(prefix="cu-smoke-")
        self._path = os.path.join(self._tmpdir, f"{self.TITLE}.txt")
        with open(self._path, "w", encoding="utf-8") as f:
            f.write("")
        _PENDING_TMPDIRS.append(self._tmpdir)
        self.addCleanup(self._remove_tmpdir)
        self.proc = subprocess.Popen(["notepad.exe", self._path])
        self.desktop = Desktop(WindowsProvider())
        try:
            self.window = self._wait_for_window()
            # UWP Notepad may not populate its UIA tree until the window is
            # activated; bring it to the foreground so element lookups work.
            with contextlib.suppress(Exception):
                self.window.activate(timeout=3.0)
        except Exception:
            # setUp failed before the test ran, so tearDown never will;
            # kill the Notepad we just spawned to avoid an orphan window.
            self._kill_notepad()
            raise

    def _remove_tmpdir(self):
        # The Notepad kill in tearDown is asynchronous; the file handle can
        # outlive the process exit, so a single rmtree can fail with the dir
        # still locked. Retry briefly before giving up.
        for _ in range(20):
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            if not os.path.exists(self._tmpdir):
                with contextlib.suppress(ValueError):
                    _PENDING_TMPDIRS.remove(self._tmpdir)
                return
            # The packaged app's handoff can outlive the initial sweep,
            # leaving a process that holds the file open. Re-sweep.
            self._kill_notepad()
            time.sleep(0.5)

    def _kill_notepad(self):
        # Windows 11 Notepad is a packaged app: the process we spawn is a
        # launcher stub that forks the real app process, which is the one
        # owning the window. Terminating only the stub leaves the window
        # behind, so kill the whole tree.
        with contextlib.suppress(Exception):
            import psutil

            parent = psutil.Process(self.proc.pid)
            for child in parent.children(recursive=True):
                with contextlib.suppress(Exception):
                    child.kill()
            parent.kill()
        with contextlib.suppress(Exception):
            self.proc.wait(timeout=5)
        # The stub exits immediately when a Notepad instance is already
        # running (the new process just hands the file to the existing app),
        # so psutil.Process(self.proc.pid) can raise NoSuchProcess and the
        # real app process would survive. Sweep by command line as a fallback:
        # our temp path is unique per test, so it identifies exactly the
        # process we started and nothing else.
        _kill_by_path(self._path)

    def tearDown(self):
        self._kill_notepad()

    def _wait_for_window(self, timeout: float = 15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                return self.desktop.connect(self.TITLE)
            except Exception:
                time.sleep(0.25)
        self.fail(f"Notepad window {self.TITLE!r} did not appear within {timeout}s")

    def test_list_windows_contains_notepad(self):
        titles = [w.title for w in self.desktop.list_windows()]
        self.assertTrue(
            any(self.TITLE in t for t in titles),
            f"{self.TITLE!r} not in window titles",
        )

    def test_window_info(self):
        info = self.window.info()
        self.assertIn(self.TITLE, info.title)
        self.assertEqual(info.process_name.lower(), "notepad.exe")
        self.assertTrue(info.is_visible)
        self.assertGreater(info.rect.width, 0)
        self.assertGreater(info.rect.height, 0)

    def _find_editor(self, role: str, timeout: float = 10.0):
        """find_all with retries: the UWP Notepad window can appear before
        its UIA tree is populated, so a single lookup can come back empty
        on slow or loaded machines."""
        deadline = time.monotonic() + timeout
        while True:
            els = self._run_with_timeout(
                lambda: self.window.find_all(role=role, max_depth=12, max_elements=2000),
                label=f"find_all({role})",
            )
            if els:
                return els
            if time.monotonic() >= deadline:
                return els
            time.sleep(0.5)

    def _editor(self):
        """The Notepad text area: the document control exposing a value pattern.

        Matched by pattern, not by name — the control is called "Text editor"
        on an English Windows and "文本编辑器" on a Chinese one. Falls back to
        the classic Win32 "edit" control (pre-Win11 Notepad).
        """
        for role in ("document", "edit"):
            for handle in self._find_editor(role, timeout=20.0):
                if "value" in handle.element.patterns:
                    return handle
        self.fail("no document/edit control with a value pattern found in Notepad")

    def test_capture_tree_has_document(self):
        # Windows 11 Notepad is a UWP app: its text area is a "document"
        # control, not the classic Win32 "edit" control. Older Windows
        # (or the classic Notepad) expose "edit" instead, so accept either.
        els = self._find_editor("document", timeout=20.0)
        if not els:
            els = self._find_editor("edit", timeout=20.0)
        self.assertGreaterEqual(len(els), 1)
        e = els[0].element
        self.assertEqual(e.window_id, self.window.window_id)
        self.assertTrue(e.enabled)

    def test_set_value(self):
        # The text area is the "document" control named "Text editor" (the
        # only element exposing ValuePattern); the Edit/Document wrappers
        # around it do not expose one.
        editor = self._editor()
        self._run_with_timeout(lambda: editor.set_value("hello from smoke test"), label="set_value")

    def test_type_text_multiline_creates_newlines(self):
        # "\n" must be a real Enter, not a dropped U+000A.
        editor = self._editor()
        try:
            self._run_with_timeout(lambda: editor.set_value(""), label="set_value")
            self._run_with_timeout(lambda: editor.click(), label="click")
            self._run_with_timeout(
                lambda: self.desktop.type_text("alpha\nbeta\n\ngamma"), label="type_text"
            )
            # UIA CurrentValue can lag the last keystroke on loaded machines;
            # retry the readback until all lines are present.
            value = ""
            for _ in range(10):
                value = self._run_with_timeout(editor.get_value, label="get_value")
                if "alpha" in value and "beta" in value and "gamma" in value:
                    break
                time.sleep(0.3)
        except ProviderError as exc:
            if "error 5" not in str(exc):
                raise
            self.skipTest(f"SendInput denied in this session: {exc}")
        # UWP Notepad reports line breaks as bare \r; classic as \r\n.
        lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.assertIn("alpha", lines)
        self.assertIn("beta", lines)
        self.assertIn("gamma", lines)

    def test_focused_control_reports_editor(self):
        editor = self._editor()
        self._run_with_timeout(lambda: editor.click(), label="click")
        self._run_with_timeout(lambda: self.window.activate(timeout=2.0), label="activate")
        focused = self._run_with_timeout(self.desktop.provider.focused_control, label="focused")
        if focused is None:
            self.skipTest("no UIA focused element (non-interactive session?)")
        self.assertIn("role", focused)
        self.assertIn("name", focused)
        self.assertIn("automation_id", focused)

    def _run_with_timeout(self, fn, timeout=10, label="op", skip_on_timeout=True):
        """Run a UIA-heavy operation in a thread so a locked-session COM
        hang doesn't block the suite forever. Skips on timeout by default;
        pass skip_on_timeout=False to fail instead (for ops where a hang
        means the environment is broken, not merely slow)."""
        import threading

        result: list = []
        exc: list = []

        def _run():
            try:
                result.append(fn())
            except Exception as e:
                exc.append(e)

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            msg = f"{label} timed out after {timeout}s (locked session?)"
            if skip_on_timeout:
                self.skipTest(msg)
            self.fail(msg)
        if exc:
            raise exc[0]
        return result[0]

    def test_screenshot(self):
        shot = self._run_with_timeout(self.desktop.screenshot, label="screenshot")
        self.assertGreater(len(shot.png_bytes), 1000)
        self.assertTrue(shot.png_bytes.startswith(b"\x89PNG"))
        self.assertGreater(shot.width, 0)
        self.assertGreater(shot.height, 0)

    def test_screenshot_region(self):
        info = self.window.info()
        r = info.rect
        shot = self._run_with_timeout(
            lambda: self.desktop.screenshot(region=r), label="screenshot_region"
        )
        self.assertTrue(shot.png_bytes.startswith(b"\x89PNG"))
        self.assertEqual(shot.width, r.width)
        self.assertEqual(shot.height, r.height)

    def test_screenshot_downscaled_png(self):
        shot = self._run_with_timeout(
            lambda: self.desktop.screenshot(max_width=320), label="screenshot_scaled_png"
        )
        self.assertTrue(shot.png_bytes.startswith(b"\x89PNG"))
        self.assertEqual(shot.mime_type, "image/png")
        if shot.rect.width > 320:
            self.assertEqual(shot.image_width, 320)
            self.assertAlmostEqual(shot.scale, 320 / shot.rect.width, places=3)
            self.assertEqual(shot.image_height, round(shot.rect.height * 320 / shot.rect.width))

    def test_screenshot_jpeg(self):
        shot = self._run_with_timeout(
            lambda: self.desktop.screenshot(max_width=640, image_format="jpeg", quality=70),
            label="screenshot_jpeg",
        )
        self.assertEqual(shot.mime_type, "image/jpeg")
        self.assertTrue(shot.png_bytes.startswith(b"\xff\xd8"))
        self.assertLessEqual(shot.image_width, 640)

    def test_screenshot_rejects_bad_format(self):
        with self.assertRaises(ProviderError):
            self.desktop.screenshot(image_format="bmp")
        with self.assertRaises(ProviderError):
            self.desktop.screenshot(quality=0)
        with self.assertRaises(ProviderError):
            self.desktop.screenshot(max_width=-1)

    def test_activate_window(self):
        # GetForegroundWindow returns 0 when no interactive session owns the
        # foreground (locked screen, headless/remote shells), so only assert
        # when the OS reports an active window at all. Other apps (toasts,
        # remote-desktop clients) can steal focus right after activation, so
        # retry, and skip rather than fail when the environment is hostile —
        # a clean CI session will pass, a busy dev desktop will skip.
        active = None
        for _ in range(10):
            self.window.activate()
            time.sleep(0.3)
            active = self.desktop.get_active_window()
            if active is not None and self.TITLE in active.title:
                return
        if active is None:
            return
        self.skipTest(f"another window stole focus during activation: {active.title!r}")

    def test_list_monitors(self):
        monitors = self.desktop.list_monitors()
        self.assertGreaterEqual(len(monitors), 1)
        self.assertEqual(sum(1 for m in monitors if m.is_primary), 1, monitors)
        for m in monitors:
            self.assertGreater(m.rect.width, 0)
            self.assertGreater(m.rect.height, 0)

    def test_terminal_window_id_is_a_real_window(self):
        provider = self.desktop.provider
        window_id = provider.terminal_window_id()
        if window_id is None:
            return  # ancestry unknowable (service/CI host): relocation is skipped
        info = provider.get_window_info(window_id)
        self.assertTrue(info.title)

    def test_move_window_round_trip(self):
        provider = self.desktop.provider
        window_id = self.window.window_id
        original = self.window.info().rect
        target = Rect(original.left + 40, original.top + 40, 500, 400)
        try:
            self._run_with_timeout(
                lambda: provider.move_window(window_id, target), label="move_window"
            )
            moved = self.window.info().rect
            self.assertAlmostEqual(moved.left, target.left, delta=8)
            self.assertAlmostEqual(moved.top, target.top, delta=8)
            self.assertAlmostEqual(moved.width, target.width, delta=16)
            self.assertAlmostEqual(moved.height, target.height, delta=16)
        finally:
            self._run_with_timeout(
                lambda: provider.move_window(window_id, original), label="restore_window"
            )

    def test_screenshot_coordinates_survive_a_move(self):
        # Relocation moves a window, so pin the screenshot<->coordinate
        # invariants across a move: Window.screenshot captures the LIVE rect
        # (not a cached one), region captures report the region verbatim in
        # Screenshot.rect, and element rects re-read after the move sit
        # inside the moved window — everything stays in the same
        # virtual-desktop coordinate space, no rescaling involved.
        provider = self.desktop.provider
        window_id = self.window.window_id
        original = self.window.info().rect
        target = Rect(max(0, original.left - 100), max(0, original.top - 100), 600, 420)
        try:
            self._run_with_timeout(
                lambda: provider.move_window(window_id, target), label="move_window"
            )
            time.sleep(0.3)
            live = self.window.info().rect

            shot = self._run_with_timeout(lambda: self.window.screenshot(), label="window shot")
            self.assertEqual((shot.rect.left, shot.rect.top), (live.left, live.top))
            self.assertEqual((shot.rect.width, shot.rect.height), (live.width, live.height))
            self.assertEqual(shot.image_width, round(live.width * shot.scale))
            self.assertEqual(shot.image_height, round(live.height * shot.scale))

            region_shot = self._run_with_timeout(
                lambda: self.desktop.screenshot(live), label="region shot"
            )
            self.assertEqual(region_shot.rect, live)
            self.assertEqual(region_shot.scale, 1.0)
            # Element coordinates are not pinned here on purpose: element
            # actions re-locate through UIA and the coordinate-click fallback
            # reads the LIVE CurrentBoundingRectangle at action time (see
            # click_element), so they follow a move by construction — and a
            # live UIA walk here would only add environment flakiness.
        finally:
            self._run_with_timeout(
                lambda: provider.move_window(window_id, original),
                timeout=30,
                label="restore_window",
            )

    def test_observe_snapshot(self):
        result = self._run_with_timeout(self.window.observe, label="observe")
        self.assertTrue(result["snapshot_id"].startswith("snap_"))
        self.assertGreater(result["element_count"], 0)
        self.assertIn(self.TITLE, result["window"])

    def test_click_element(self):
        # Click the text editor; focus should land in it, then typing works.
        # SendInput is denied (error 5) in non-interactive sessions (locked
        # screen, headless shells), so skip the input part when that happens.
        editor = self._editor()
        try:
            self._run_with_timeout(lambda: editor.click(), label="click")
            self._run_with_timeout(lambda: self.desktop.type_text("typed"), label="type_text")
            self._run_with_timeout(lambda: self.desktop.press_key("ctrl+a"), label="press_key")
            self._run_with_timeout(lambda: self.desktop.press_key("delete"), label="press_key")
        except ProviderError as exc:
            if "error 5" not in str(exc):
                raise

    def test_unknown_window_id(self):
        from python_computer_use.providers.base import ElementNotFoundError

        with self.assertRaises(ElementNotFoundError):
            self.desktop.provider.get_window_info("w99999")

    def test_unknown_key_raises(self):
        from python_computer_use.providers.base import ProviderError

        with self.assertRaises(ProviderError):
            self._run_with_timeout(lambda: self.desktop.press_key("not-a-key"), label="press_key")

    # ── Keys, typing readback, owned dialogs ────────────────────────────

    def _input(self, fn, label):
        """Run an input call; skip when SendInput is denied (locked/headless session)."""
        try:
            return self._run_with_timeout(fn, label=label)
        except ProviderError as exc:
            if "error 5" in str(exc):
                self.skipTest(f"SendInput denied in this session: {exc}")
            raise

    def _focused_editor(self):
        editor = self._editor()
        self._run_with_timeout(lambda: editor.set_value(""), label="set_value")
        self._run_with_timeout(lambda: editor.click(), label="click")
        self._run_with_timeout(lambda: self.window.activate(timeout=3.0), label="activate")
        return editor

    def _value_until(self, editor, predicate, tries=10):
        value = ""
        for _ in range(tries):
            value = self._run_with_timeout(editor.get_value, label="get_value")
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            if predicate(value):
                break
            time.sleep(0.3)
        return value

    def test_backspace_and_navigation_keys(self):
        # Home/End are "extended" keys: without the flag they can arrive as
        # numpad 7/1 (digits when NumLock is on).
        editor = self._focused_editor()
        self._input(lambda: self.desktop.type_text("abc"), "type_text")
        self._input(lambda: self.desktop.press_key("home"), "home")
        self._input(lambda: self.desktop.type_text("X"), "type_text")
        self._input(lambda: self.desktop.press_key("end"), "end")
        self._input(lambda: self.desktop.press_key("backspace"), "backspace")
        self.assertEqual(self._value_until(editor, lambda v: v == "Xab"), "Xab")

    def test_layout_resolved_punctuation_keys(self):
        # Single characters go through the keyboard layout, including the
        # Shift (+, @ on US) or AltGr (@ on German) they need.
        editor = self._focused_editor()
        for char in (";", "+", "-", "@"):
            self._input(lambda c=char: self.desktop.press_key(c), f"press_key({char})")
        self.assertEqual(self._value_until(editor, lambda v: v == ";+-@"), ";+-@")

    def test_type_text_emoji_surrogate_pair(self):
        editor = self._focused_editor()
        self._input(lambda: self.desktop.type_text("a😀b"), "type_text")
        self.assertEqual(self._value_until(editor, lambda v: v == "a😀b"), "a😀b")

    def test_type_text_readback_passes_on_real_editor(self):
        self._focused_editor()
        result = self._input(
            lambda: self.desktop.type_text_with_readback("readback\nworks"), "type_text"
        )
        if not result["performed"]:
            self.skipTest(f"focused control exposes no value: {result['detail']}")
        self.assertTrue(result["passed"], result)

    def _open_save_as(self):
        """Open Notepad's Save As dialog (ctrl+shift+s); closed again on cleanup."""
        self._run_with_timeout(lambda: self.window.activate(timeout=3.0), label="activate")
        self._input(lambda: self.desktop.press_key("ctrl+shift+s"), "ctrl+shift+s")
        try:
            dialog = self._run_with_timeout(
                lambda: self.desktop.wait_for_window("save as", timeout=8.0), label="wait dialog"
            )
        except Exception as exc:
            self.skipTest(f"Save As dialog did not open: {exc}")

        def close():
            with contextlib.suppress(Exception):
                dialog.activate(timeout=2.0)
                self.desktop.press_key("esc")
                self.desktop.wait_for_window_closed(dialog.window_id, timeout=5.0)

        self.addCleanup(close)
        return dialog

    def test_save_as_dialog_is_owned_by_notepad(self):
        dialog = self._open_save_as()
        self.assertNotEqual(dialog.window_id, self.window.window_id)
        self.assertTrue(
            self.desktop.receives_input_for(self.window.window_id, dialog.window_id),
            f"owner of {dialog.title!r} is "
            f"{self.desktop.provider.owner_window_id(dialog.window_id)!r}, "
            f"expected Notepad {self.window.window_id!r}",
        )

    def test_batch_types_into_owned_dialog(self):
        dialog = self._open_save_as()
        result = self._run_with_timeout(
            lambda: self.window.batch([{"action": "type_text", "text": "cu-dialog-name"}]),
            label="batch",
        )
        step = result["results"][0]
        self.assertEqual(result["status"], "success", step)
        self.assertEqual(step["delivered_to"]["window_id"], dialog.window_id)
        self.assertFalse(step.get("auto_activated", False), "focus should not leave the dialog")

    # ── In-app search and single-element reads ──────────────────────────

    def test_find_elements_matches_tree_walk(self):
        """The in-app search (UIA FindAll) finds the same controls as a walk + filter."""
        from python_computer_use.core.locator import Locator

        provider = self.desktop.provider
        wid = self.window.window_id
        for role in ("document", "edit", "button"):
            fast = self._run_with_timeout(
                lambda r=role: provider.find_elements(wid, role=r), label=f"find_elements({role})"
            )
            walked = self._run_with_timeout(
                lambda: provider.capture_tree(wid, max_depth=40, max_elements=5000).elements,
                label="capture_tree",
            )
            slow = Locator(walked).find(role=role)
            self.assertEqual(
                sorted(e.identity for e in fast), sorted(e.identity for e in slow), role
            )

    def test_read_element_sees_live_value(self):
        editor = self._editor()
        self._run_with_timeout(lambda: editor.set_value("live read"), label="set_value")
        live = self._run_with_timeout(
            lambda: self.desktop.provider.read_element(editor.element), label="read_element"
        )
        self.assertEqual((live.value or "").replace("\r", ""), "live read")
        self.assertEqual(live.runtime_id, editor.element.runtime_id)

    def test_read_element_of_closed_window_is_not_found(self):
        from python_computer_use.providers.base import ElementNotFoundError

        editor = self._editor()
        self._kill_notepad()
        time.sleep(1.0)
        with self.assertRaises((ElementNotFoundError, ProviderError)):
            self.desktop.provider.read_element(editor.element)

    def test_timing_report(self):
        """Prints walk vs in-app search vs single-element read times (always passes).

        Compare these numbers before/after changes, and on a browser window:
        set PCU_TIMING_TITLE to a window title substring (e.g. "Chrome").
        """
        import sys

        provider = self.desktop.provider
        target = self.window
        title = os.environ.get("PCU_TIMING_TITLE")
        if title:
            target = self.desktop.connect(title)
        wid = target.window_id

        def timed(fn, label):
            start = time.perf_counter()
            out = self._run_with_timeout(fn, timeout=60, label=label)
            return out, (time.perf_counter() - start) * 1000

        walk, t_walk = timed(
            lambda: provider.capture_tree(wid, max_depth=20, max_elements=3000), "walk"
        )
        found, t_find = timed(lambda: provider.find_elements(wid, role="button"), "find")
        lines = [
            f"window: {target.title!r}",
            f"tree walk 20/3000:      {t_walk:8.1f} ms  ({len(walk.elements)} elements, "
            f"truncated={walk.truncated})",
            f"find_elements(button):  {t_find:8.1f} ms  ({len(found)} matches)",
        ]
        if found:
            el = found[0]
            _, t_read = timed(lambda: provider.read_element(el), "read")
            _, t_walk_locate = timed(
                lambda: provider._locate_walk(provider._root_element(wid), el), "walk locate"
            )
            lines += [
                f"read_element:           {t_read:8.1f} ms",
                f"walk locate (old path): {t_walk_locate:8.1f} ms",
            ]
        print("\n[timing] " + "\n[timing] ".join(lines), file=sys.stderr)

    def test_dialog_controls_in_owner_tree(self):
        """Probe: are an owned dialog's controls part of the owner's UIA tree?

        Pass = element steps (set_value on the file-name box) work in a batch
        on the main window. Fail = they need a batch on the dialog's own
        window_id; only keyboard input reaches the dialog from the owner's batch.
        """
        from python_computer_use.core.desktop import DEEP_MAX_DEPTH, DEEP_MAX_ELEMENTS

        dialog = self._open_save_as()
        budget = {"max_depth": DEEP_MAX_DEPTH, "max_elements": DEEP_MAX_ELEMENTS}
        # 1148 = the common file dialog's file-name box (locale-independent).
        in_dialog = self._run_with_timeout(
            lambda: dialog.find_all(automation_id="1148", **budget), label="find in dialog"
        )
        if not in_dialog:
            self.skipTest("file-name box (automation_id 1148) not found in the dialog itself")
        in_owner = self._run_with_timeout(
            lambda: self.window.find_all(automation_id="1148", **budget), label="find in owner"
        )
        self.assertTrue(in_owner, "dialog controls are NOT in the owner's tree")


if __name__ == "__main__":
    unittest.main()
