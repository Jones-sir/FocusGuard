# -*- coding: utf-8 -*-
"""GUI-logic tests for the in-app ConfirmDialog.  Never flashes on screen."""
import sys
import tkinter as tk
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from focusguard.confirm_dialog import ConfirmDialog  # noqa: E402


class ConfirmDialogTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self._orig_deiconify = tk.Toplevel.deiconify
        tk.Toplevel.deiconify = lambda self, *a, **k: None
        self.calls = []

    def tearDown(self):
        tk.Toplevel.deiconify = self._orig_deiconify
        try:
            self.root.destroy()
        except Exception:
            pass

    def make(self, **extra):
        return ConfirmDialog(
            self.root,
            eyebrow="● 专注守卫 · 结束专注",
            title="确定要提前结束专注模式吗？",
            message="已坚持 5 分钟，剩余 40 分钟。",
            yes_text="是，结束专注",
            no_text="否，继续专注",
            on_yes=lambda: self.calls.append("yes"),
            on_no=lambda: self.calls.append("no"),
            on_close=lambda: self.calls.append("close"),
            **extra,
        )

    def test_yes_closes_then_invokes_callbacks_in_order(self):
        dlg = self.make()
        self.assertTrue(dlg.win is not None)
        dlg.confirm()
        self.assertEqual(self.calls, ["close", "yes"])
        self.assertIsNone(dlg.win)
        # Second click is a no-op.
        dlg.confirm()
        dlg.cancel()
        self.assertEqual(self.calls, ["close", "yes"])

    def test_cancel_invokes_no(self):
        dlg = self.make()
        dlg.cancel()
        self.assertEqual(self.calls, ["close", "no"])

    def test_force_close_does_not_answer(self):
        dlg = self.make()
        dlg.force_close()
        self.assertEqual(self.calls, ["close"])
        self.assertIsNone(dlg.win)


if __name__ == "__main__":
    unittest.main(verbosity=2)
