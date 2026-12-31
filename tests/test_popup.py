# -*- coding: utf-8 -*-
"""GUI-logic test for the quiz popup.  Runs without showing a window on screen."""
import sys
import time
import tkinter as tk
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from focusguard.popup import QuizPopup  # noqa: E402
from focusguard.quiz import QuizEngine  # noqa: E402


class PopupLogicTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        # Keep the Toplevel withdrawn so the test never flashes on the desktop.
        self._orig_deiconify = tk.Toplevel.deiconify
        tk.Toplevel.deiconify = lambda self, *a, **k: None
        self.solved_calls = []
        import threading
        self.suspend = threading.Event()
        self.engine = QuizEngine()
        self.popup = QuizPopup(self.root, self.engine, lambda: self.solved_calls.append(1), self.suspend)

    def tearDown(self):
        try:
            self.popup.close_force()
        except Exception:
            pass
        tk.Toplevel.deiconify = self._orig_deiconify
        try:
            self.root.destroy()
        except Exception:
            pass

    def pump(self, ms):
        end = time.monotonic() + ms / 1000.0
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.01)

    def test_requires_correct_answer_to_close(self):
        self.popup.show(today_count=3, test=True)
        self.assertTrue(self.popup.is_active)
        q = self.popup.question
        self.assertIsNotNone(q)

        # Empty submit: stays open, not counted as a wrong attempt.
        self.popup.var.set("")
        self.popup._submit()
        self.assertTrue(self.popup.is_active)
        self.assertEqual(self.popup.wrong_count, 0)
        self.assertIn("先输入答案", self.popup.feedback_label.cget("text"))

        # First wrong answer: stays open, no hint yet.
        self.popup.var.set(str(q.answer + 1))
        self.popup._submit()
        self.assertTrue(self.popup.is_active)
        self.assertEqual(self.popup.wrong_count, 1)
        self.assertIn("算错了", self.popup.feedback_label.cget("text"))
        self.assertEqual(self.popup.var.get(), "")

        # Second wrong answer: decomposition hint appears.
        self.popup.var.set(str(q.answer - 1))
        self.popup._submit()
        self.assertTrue(self.popup.is_active)
        self.assertEqual(self.popup.wrong_count, 2)
        self.assertIn(f"{q.b} 拆成", self.popup.feedback_label.cget("text"))
        self.assertEqual(self.solved_calls, [])

        # Correct answer: closes shortly afterwards and notifies the app.
        self.popup.var.set(str(q.answer))
        self.popup._submit()
        self.assertTrue(self.popup.solved)
        self.pump(950)
        self.assertFalse(self.popup.is_active)
        self.assertEqual(self.solved_calls, [1])

    def test_alt_f4_handler_is_swallowed(self):
        self.popup.show(today_count=0, test=True)
        self.assertEqual(self.popup._ignore_close(), "break")
        self.assertTrue(self.popup.is_active)

    def test_prompt_animation_attached_and_cleaned_up(self):
        self.popup.show(
            today_count=0, test=False, context="daily_entry",
            prompt_text="你点进来是为了做什么？", prompt_mode="off", prompt_speed="fast",
        )
        self.assertIsNotNone(self.popup._prompt_anim)
        self.assertEqual(self.popup.context, "daily_entry")
        self.pump(320)
        self.assertIsNotNone(self.popup._prompt_anim)
        self.popup.close_force()
        self.assertIsNone(self.popup._prompt_anim)
        self.assertFalse(self.popup.is_active)

    def test_no_prompt_by_default(self):
        self.popup.show(today_count=0, test=True)
        self.assertIsNone(self.popup._prompt_anim)
        self.assertIsNotNone(self.popup.dismiss_btn)
        self.assertEqual(self.popup.dismiss_btn.cget("text"), "✕")

    def test_dismiss_button_closes_popup_without_solving(self):
        dismiss_calls, solved_calls = [], []
        popup = QuizPopup(
            self.root, self.engine,
            lambda: solved_calls.append(1), self.suspend,
            lambda: dismiss_calls.append(1),
        )
        self.addCleanup(popup.close_force)
        popup.show(
            today_count=2, test=False, context="daily_entry",
            prompt_text="你点进来是为了做什么？", prompt_mode="off",
            dismiss_text="关掉这个窗口",
        )
        self.assertIsNotNone(popup.dismiss_btn)
        self.assertEqual(popup.dismiss_btn.cget("text"), "✕")
        popup._dismiss()
        self.assertFalse(popup.is_active)
        self.assertIsNone(popup.dismiss_btn)
        self.assertEqual(dismiss_calls, [1])
        self.assertEqual(solved_calls, [])
        # A second click or a later submit does nothing.
        popup._dismiss()
        popup._submit()
        self.assertEqual(dismiss_calls, [1])
        self.assertEqual(solved_calls, [])

    def test_dismiss_ignored_after_correct_answer(self):
        dismiss_calls, solved_calls = [], []
        popup = QuizPopup(
            self.root, self.engine,
            lambda: solved_calls.append(1), self.suspend,
            lambda: dismiss_calls.append(1),
        )
        self.addCleanup(popup.close_force)
        popup.show(today_count=0, test=True)
        popup.var.set(str(popup.question.answer))
        popup._submit()
        popup._dismiss()
        self.assertEqual(dismiss_calls, [])
        self.pump(900)
        self.assertEqual(solved_calls, [1])
        self.assertEqual(dismiss_calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
