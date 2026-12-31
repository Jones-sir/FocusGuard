# -*- coding: utf-8 -*-
"""Pure logic tests for focus mode, URL matching, grace timer and weekly report."""
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from focusguard.focus import (  # noqa: E402
    FocusSession,
    ViolationTimer,
    display_url,
    normalize_url,
    urls_match,
)
from focusguard.state import HistoryStore  # noqa: E402


class UrlTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(
            normalize_url("https://chat.deepseek.com/a/chat/s/abc-123/"),
            "https://chat.deepseek.com/a/chat/s/abc-123",
        )
        self.assertEqual(
            normalize_url(" HTTP://Example.COM:80/a/?x=1#frag "),
            "http://example.com/a?x=1",
        )
        self.assertEqual(normalize_url("chat.deepseek.com/a/chat/s/abc"),
                         "https://chat.deepseek.com/a/chat/s/abc")
        self.assertEqual(normalize_url("about:blank"), "")
        self.assertEqual(normalize_url(""), "")

    def test_match_exact_conversation_only(self):
        allowed = "https://chat.deepseek.com/a/chat/s/7f8c1e1b-4c5e-45bb-8a4b-7922674d6ae9"
        self.assertTrue(urls_match(allowed, allowed))
        self.assertTrue(urls_match(allowed + "#bottom", allowed))
        self.assertTrue(urls_match(allowed + "/", allowed))
        self.assertFalse(urls_match(
            "https://chat.deepseek.com/a/chat/s/another-id", allowed))
        self.assertFalse(urls_match("https://chat.deepseek.com/", allowed))
        self.assertFalse(urls_match("https://www.bilibili.com/", allowed))
        self.assertFalse(urls_match("", allowed))

    def test_schemeless_address_bar_value(self):
        # Edge/Chrome shows http(s) URLs without the scheme in some cases.
        allowed = "http://127.0.0.1:8765/study"
        self.assertTrue(urls_match("127.0.0.1:8765/study", allowed))
        self.assertTrue(urls_match("127.0.0.1:8765/study", "https://127.0.0.1:8765/study"))
        self.assertFalse(urls_match("127.0.0.1:8765/chat", allowed))

    def test_query_is_significant(self):
        self.assertFalse(urls_match("https://example.com/chat?id=2",
                                    "https://example.com/chat?id=1"))

    def test_display_url(self):
        self.assertEqual(display_url("https://chat.deepseek.com/a/chat/s/abc", 60),
                         "chat.deepseek.com/a/chat/s/abc")
        self.assertTrue(display_url("https://chat.deepseek.com/" + "x" * 100, 20).endswith("…"))


class SessionTests(unittest.TestCase):
    def test_remaining_and_expiry(self):
        s = FocusSession(allowed_url="https://example.com/a", started_at=1000.0,
                         ends_at=1000.0 + 45 * 60, duration_min=45)
        self.assertEqual(s.remaining(now=1000.0), 45 * 60)
        self.assertFalse(s.expired(now=1000.0 + 44 * 60))
        self.assertTrue(s.expired(now=1000.0 + 45 * 60))
        self.assertEqual(s.remaining(now=1000.0 + 50 * 60), 0)
        self.assertEqual(s.elapsed_minutes(now=1000.0 + 50 * 60), 45.0)

    def test_unlimited(self):
        s = FocusSession(allowed_url="https://example.com/a", started_at=1000.0,
                         duration_min=0, ends_at=0.0)
        self.assertTrue(s.unlimited)
        self.assertEqual(s.remaining(now=999999.0), -1)
        self.assertFalse(s.expired(now=999999.0))

    def test_roundtrip(self):
        s = FocusSession(allowed_url="https://example.com/a", allowed_hwnd=123,
                         started_at=1000.0, ends_at=2000.0, duration_min=16,
                         title="学习", violations=2, on_task_seconds=12.5)
        s2 = FocusSession.from_dict(s.to_dict())
        self.assertEqual(s2, s)


class ViolationTimerTests(unittest.TestCase):
    def test_grace_and_single_fire(self):
        t = ViolationTimer(grace=1.5)
        self.assertFalse(t.update(0.0, on_task=True))
        self.assertFalse(t.update(1.0, on_task=False))
        self.assertFalse(t.update(2.0, on_task=False))
        self.assertTrue(t.update(2.5, on_task=False))
        # Stays quiet until reset, even while still off task.
        self.assertFalse(t.update(5.0, on_task=False))
        t.reset()
        self.assertFalse(t.update(6.0, on_task=False))
        self.assertTrue(t.update(7.5, on_task=False))

    def test_returning_to_task_disarms(self):
        t = ViolationTimer(grace=1.5)
        self.assertFalse(t.update(0.0, on_task=False))
        self.assertFalse(t.update(1.4, on_task=True))
        self.assertFalse(t.update(2.0, on_task=False))
        self.assertFalse(t.update(3.0, on_task=False))
        self.assertTrue(t.update(3.5, on_task=False))


class HistoryTests(unittest.TestCase):
    def test_daily_and_weekly(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "history.json"
            h = HistoryStore(path)
            day = dt.date(2026, 12, 21)  # Monday
            h.record("channels", 2, when=day)
            h.record("deviations", 1, when=day)
            h.record("quizzes", 3, when=day)
            h.record("focus_minutes", 25, when=day)
            h.record("focus_sessions", 1, when=day)
            h.record("focus_completed", 1, when=day)
            h.record("channels", 1, when=day + dt.timedelta(days=6))
            h.record("channels", 9, when=dt.date(2026, 12, 28))  # next week, excluded

            self.assertEqual(h.today_total(day), 3)
            self.assertEqual(h.day(day)["focus_minutes"], 25)

            # Persistence
            h2 = HistoryStore(path)
            self.assertEqual(h2.day(day)["quizzes"], 3)

            # First call only initializes the week marker: no surprise report.
            self.assertIsNone(h2.maybe_weekly_report(today=dt.date(2026, 12, 22)))
            # Same ISO week: still nothing.
            self.assertIsNone(h2.maybe_weekly_report(today=dt.date(2026, 12, 23)))

            # Next week: report for 12/21-12/27 once.
            report = h2.maybe_weekly_report(today=dt.date(2026, 12, 28))
            self.assertIsNotNone(report)
            self.assertIn("拦下冲动 4 次", report)  # 2+1 channels + 1 deviation
            self.assertIn("专注模式 1 次", report)
            self.assertIn("共 25 分钟", report)
            self.assertIn("算对乘法题 3 道", report)
            self.assertNotIn("9", report)  # next week's 9 channels excluded
            self.assertIsNone(h2.maybe_weekly_report(today=dt.date(2026, 12, 29)))

    def test_first_run_never_reports(self):
        with tempfile.TemporaryDirectory() as td:
            h = HistoryStore(Path(td) / "history.json")
            self.assertIsNone(h.maybe_weekly_report(today=dt.date(2026, 12, 28)))
            self.assertIsNone(h.previous_week_report(today=dt.date(2026, 12, 28)))

    def test_previous_week_report_manual(self):
        with tempfile.TemporaryDirectory() as td:
            h = HistoryStore(Path(td) / "history.json")
            h.record("channels", 1, when=dt.date(2026, 12, 24))
            rep = h.previous_week_report(today=dt.date(2026, 12, 30))
            self.assertIsNotNone(rep)
            self.assertIn("12/21–12/27", rep)

    def test_daily_mode_counts_in_report(self):
        with tempfile.TemporaryDirectory() as td:
            h = HistoryStore(Path(td) / "history.json")
            day = dt.date(2026, 12, 22)
            h.record("daily_entries", 4, when=day)
            h.record("daily_reminders", 2, when=day)
            self.assertEqual(h.day(day)["daily_entries"], 4)
            self.assertEqual(h.day(day)["daily_reminders"], 2)
            rep = h.previous_week_report(today=dt.date(2026, 12, 30))
            self.assertIsNotNone(rep)
            self.assertIn("日常模式：入口题 4 次 · 定时提醒 2 次", rep)


if __name__ == "__main__":
    unittest.main(verbosity=2)
