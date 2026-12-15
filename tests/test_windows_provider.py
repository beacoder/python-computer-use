from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
import time
import unittest

from computer_use.providers.base import ProviderError

IS_WINDOWS = platform.system() == "Windows"


@unittest.skipUnless(IS_WINDOWS, "requires a Windows desktop")
class WindowsProviderSmokeTests(unittest.TestCase):
    """End-to-end smoke tests against a real Notepad window."""

    TITLE = "cu-smoke-test"

    def setUp(self):
        from computer_use.core.desktop import Desktop
        from computer_use.providers.windows import WindowsProvider

        self._tmpdir = tempfile.mkdtemp(prefix="cu-smoke-")
        self._path = os.path.join(self._tmpdir, f"{self.TITLE}.txt")
        with open(self._path, "w", encoding="utf-8") as f:
            f.write("")
        self.addCleanup(shutil.rmtree, self._tmpdir, ignore_errors=True)
        self.proc = subprocess.Popen(["notepad.exe", self._path])
        self.desktop = Desktop(WindowsProvider())
        try:
            self.window = self._wait_for_window()
        except Exception:
            # setUp failed before the test ran, so tearDown never will;
            # kill the Notepad we just spawned to avoid an orphan window.
            self._kill_notepad()
            raise

    def _kill_notepad(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass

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

    def test_capture_tree_has_document(self):
        # Windows 11 Notepad is a UWP app: its text area is a "document"
        # control, not the classic Win32 "edit" control.
        els = self.window.find_all(role="document")
        self.assertGreaterEqual(len(els), 1)
        e = els[0].element
        self.assertEqual(e.window_id, self.window.window_id)
        self.assertTrue(e.enabled)

    def test_set_value(self):
        # The text area is a "thumb" named "Text editor" (the only element
        # exposing ValuePattern); the "document" nodes do not.
        editor = self.window.find(role="thumb", name="Text editor")
        editor.set_value("hello from smoke test")

    def test_screenshot(self):
        shot = self.desktop.screenshot()
        self.assertGreater(len(shot.png_bytes), 1000)
        self.assertTrue(shot.png_bytes.startswith(b"\x89PNG"))
        self.assertGreater(shot.width, 0)
        self.assertGreater(shot.height, 0)

    def test_screenshot_region(self):
        info = self.window.info()
        r = info.rect
        shot = self.desktop.screenshot(region=r)
        self.assertTrue(shot.png_bytes.startswith(b"\x89PNG"))
        self.assertEqual(shot.width, r.width)
        self.assertEqual(shot.height, r.height)

    def test_activate_window(self):
        self.window.activate()
        time.sleep(0.5)
        # GetForegroundWindow returns 0 when no interactive session owns the
        # foreground (locked screen, headless/remote shells), so only assert
        # when the OS reports an active window at all.
        active = self.desktop.get_active_window()
        if active is not None:
            self.assertIn(self.TITLE, active.title)

    def test_observe_snapshot(self):
        result = self.window.observe()
        self.assertTrue(result["snapshot_id"].startswith("snap_"))
        self.assertGreater(result["element_count"], 0)
        self.assertIn(self.TITLE, result["window"])

    def test_click_element(self):
        # Click the text editor; focus should land in it, then typing works.
        # SendInput is denied (error 5) in non-interactive sessions (locked
        # screen, headless shells), so skip the input part when that happens.
        editor = self.window.find(role="thumb", name="Text editor")
        try:
            editor.click()
            self.desktop.type_text("typed")
            self.desktop.press_key("ctrl+a")
            self.desktop.press_key("delete")
        except ProviderError as exc:
            if "error 5" not in str(exc):
                raise

    def test_unknown_window_id(self):
        from computer_use.providers.base import ElementNotFoundError

        with self.assertRaises(ElementNotFoundError):
            self.desktop.provider.get_window_info("w99999")

    def test_unknown_key_raises(self):
        from computer_use.providers.base import ProviderError

        with self.assertRaises(ProviderError):
            self.desktop.press_key("not-a-key")


if __name__ == "__main__":
    unittest.main()
