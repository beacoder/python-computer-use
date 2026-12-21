from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest.mock import patch

from python_computer_use import cli
from python_computer_use.core.desktop import Desktop
from tests.test_core import FakeProvider


class CliTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        patcher = patch.object(cli, "_desktop", lambda: Desktop(self.provider))
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_success(self):
        code, out, _ = self.run_cli("find", "Excel", "--role", "button", "--name", "Save")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["automation_id"], "FileSave")

    def test_missing_window_is_one_line_with_exit_3(self):
        code, _, err = self.run_cli("observe", "NoSuchApp")
        self.assertEqual(code, 3)
        self.assertEqual(err.count("\n"), 1)
        self.assertIn("[not_found]", err)
        self.assertIn("Next:", err)

    def test_ambiguous_element_exit_3(self):
        code, _, err = self.run_cli("element", "Excel", "click", "--role", "button")
        self.assertEqual(code, 3)
        self.assertIn("[ambiguous]", err)

    def test_bad_arguments_exit_2(self):
        code, _, err = self.run_cli("screenshot", "--region", "1,2,x,4")
        self.assertEqual(code, 2)
        self.assertIn("--region must be", err)
        code, _, err = self.run_cli("verify", "Excel", "value", "--name", "Save")
        self.assertEqual(code, 2)
        self.assertIn("requires --expected", err)

    def test_failed_check_exit_1(self):
        code, out, _ = self.run_cli(
            "verify", "Excel", "state", "--name", "Gridlines", "--expected", "checked"
        )
        self.assertEqual((code, json.loads(out)), (1, {"verified": False}))

    def test_other_errors_exit_4(self):
        self.provider.press_key = lambda key: (_ for _ in ()).throw(RuntimeError("boom"))
        code, _, err = self.run_cli("key", "enter")
        self.assertEqual(code, 4)
        self.assertIn("RuntimeError: boom", err)

    def test_interrupt_exit_130(self):
        def interrupt(*_a, **_k):
            raise KeyboardInterrupt

        self.provider.click = interrupt
        self.assertEqual(self.run_cli("click", "1", "2")[0], 130)


if __name__ == "__main__":
    unittest.main()
