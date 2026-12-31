# -*- coding: utf-8 -*-
"""Offline unit tests: python -m unittest discover -s tests -v"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from focusguard.detector import classify_uia_snapshot  # noqa: E402
from focusguard.quiz import Question, QuizEngine, sanitize_input  # noqa: E402
from focusguard.state import StatsStore  # noqa: E402


class QuizTests(unittest.TestCase):
    def test_generated_questions_obey_constraints(self):
        eng = QuizEngine()
        last = None
        seen = set()
        for _ in range(300):
            q = eng.new_question()
            self.assertGreaterEqual(q.a, 2)
            self.assertLessEqual(q.a, 9)
            self.assertGreaterEqual(q.b, 11)
            self.assertLessEqual(q.b, 99)
            self.assertNotEqual(q.b % 10, 0)
            self.assertEqual(q.answer, q.a * q.b)
            self.assertNotEqual(q, last)  # never the same question twice in a row
            last = q
            seen.add(q)
        self.assertGreater(len(seen), 30)  # reasonably varied

    def test_check_accepts_only_exact_numeric_answer(self):
        q = Question(7, 43)
        self.assertTrue(QuizEngine.check(q, "301"))
        self.assertTrue(QuizEngine.check(q, " 301 "))
        self.assertFalse(QuizEngine.check(q, "300"))
        self.assertFalse(QuizEngine.check(q, ""))
        self.assertFalse(QuizEngine.check(q, "abc"))
        self.assertFalse(QuizEngine.check(q, "301.0"))
        self.assertFalse(QuizEngine.check(q, "-301"))
        self.assertFalse(QuizEngine.check(q, "0301x"))

    def test_sanitize_input_allows_only_short_digits(self):
        self.assertTrue(sanitize_input(""))
        self.assertTrue(sanitize_input("301"))
        self.assertTrue(sanitize_input("9999"))
        self.assertFalse(sanitize_input("12345"))
        self.assertFalse(sanitize_input("12a"))
        self.assertFalse(sanitize_input("３０１"))  # full-width digits are rejected
        self.assertFalse(sanitize_input("-1"))

    def test_hint_decomposes_two_digit_number(self):
        q = Question(7, 43)
        hint = QuizEngine.hint(q)
        self.assertIn("40 + 3", hint)
        self.assertIn("7×40", hint)
        self.assertIn("7×3", hint)
        self.assertEqual(q.text, "7 × 43 = ?")


class DetectorSignatureTests(unittest.TestCase):
    def test_channels_embedded_view_matches(self):
        # Abridged snapshot of the real Weixin 4.2 Channels UIA tree.
        nodes = [
            ("PaneControl", "WeChat", "Chrome_WidgetWin_0", False),
            ("PaneControl", "", "TabStripRegionView", True),
            ("PaneControl", "", "DropDownTabRowView", True),
            ("TextControl", "视频号", "Label", True),
            ("PaneControl", "", "DiscoverySidePanel", False),
            ("TextControl", "发现", "Label", False),
            ("TextControl", "朋友圈", "Label", False),
            ("TextControl", "视频号", "Label", False),
        ]
        self.assertTrue(classify_uia_snapshot(nodes))

    def test_english_channels_view_matches(self):
        nodes = [
            ("PaneControl", "WeChat", "Chrome_WidgetWin_0", False),
            ("PaneControl", "", "TabStripRegionView", True),
            ("TextControl", "Channels", "Label", True),
            ("PaneControl", "", "DiscoverySidePanel", False),
        ]
        self.assertTrue(classify_uia_snapshot(nodes))

    def test_moments_active_tab_is_not_channels(self):
        # Moments uses the same Discovery side panel (which lists "视频号"),
        # but its active tab is 朋友圈, so it must NOT match.
        nodes = [
            ("PaneControl", "WeChat", "Chrome_WidgetWin_0", False),
            ("PaneControl", "", "TabStripRegionView", True),
            ("PaneControl", "", "DropDownTabRowView", True),
            ("TextControl", "朋友圈", "Label", True),
            ("PaneControl", "", "DiscoverySidePanel", False),
            ("TextControl", "发现", "Label", False),
            ("TextControl", "朋友圈", "Label", False),
            ("TextControl", "视频号", "Label", False),
        ]
        self.assertFalse(classify_uia_snapshot(nodes))

    def test_article_mentioning_channels_is_not_channels(self):
        nodes = [
            ("PaneControl", "WeChat", "Chrome_WidgetWin_0", False),
            ("PaneControl", "", "TabStripRegionView", True),
            ("TextControl", "一篇介绍视频号的文章", "Label", True),
            ("PaneControl", "", "DiscoverySidePanel", False),
            ("TextControl", "视频号", "Label", False),
        ]
        self.assertFalse(classify_uia_snapshot(nodes))

    def test_chat_ui_never_matches(self):
        nodes = [
            ("WindowControl", "Weixin", "mmui::MainWindow", False),
            ("ButtonControl", "视频号", "mmui::ExtensionDiscoverContentCell", False),
            ("TextControl", "视频号", "mmui::XTextView", False),
        ]
        self.assertFalse(classify_uia_snapshot(nodes))


class StatsTests(unittest.TestCase):
    def test_bump_persist_and_rollover(self):
        import datetime as dt

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "state.json"
            today = lambda: dt.date(2026, 12, 29)
            s = StatsStore(path, today_fn=today)
            self.assertEqual(s.today, 0)
            self.assertEqual(s.bump(dt.datetime(2026, 12, 29, 10, 0, 0)), 1)
            self.assertEqual(s.bump(dt.datetime(2026, 12, 29, 11, 0, 0)), 2)
            self.assertEqual(s.total, 2)
            self.assertEqual(s.last_time, "11:00:00")

            s2 = StatsStore(path, today_fn=today)
            self.assertEqual(s2.today, 2)
            self.assertEqual(s2.total, 2)
            self.assertEqual(s2.last_time, "11:00:00")
            # A new day resets today's count only.
            self.assertEqual(s2.bump(dt.datetime(2026, 12, 30, 9, 0, 0)), 1)
            self.assertEqual(s2.total, 3)
            self.assertEqual(s2.today, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
