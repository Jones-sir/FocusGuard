# -*- coding: utf-8 -*-
"""Tray confirm flow, focus-tick exemptions, daily handlers and queued-violation suppression."""
import logging
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from focusguard.app import FocusGuardApp  # noqa: E402
from focusguard.daily import (  # noqa: E402
    ENTRY_PROMPT_TEXT,
    DailyConfig,
    DailyEngine,
    ForegroundInfo,
)
from focusguard.focus import FocusSession, ViolationTimer  # noqa: E402
from focusguard.state import HistoryStore, StatsStore  # noqa: E402


def make_focus_fake(td, *, session=True):
    fake = SimpleNamespace(
        stop_event=threading.Event(),
        focus_dialog_open=threading.Event(),
        modal_open=threading.Event(),
        suspend_refocus=threading.Event(),
        popup_active=threading.Event(),
        focus_restore_event=threading.Event(),
        focus_lock=threading.RLock(),
        focus_session=None,
        last_browser=(0, "", "", 0.0),
        queue=queue.Queue(),
        log=logging.getLogger("test"),
    )
    if session:
        fake.focus_session = FocusSession(
            allowed_url="https://chat.deepseek.com/a/chat/s/abc",
            allowed_hwnd=0, duration_min=0, ends_at=0.0,
        )
    fake._focus_active = lambda: fake.focus_session is not None
    return fake


def foreign_hwnd(pid=4242):
    """A non-FocusGuard, non-shell foreground window (e.g. Notepad)."""
    return SimpleNamespace(hwnd=0x2222, pid=pid)


class TrayConfirmQueueTests(unittest.TestCase):
    def make_app(self, td):
        fake = SimpleNamespace(
            stats=StatsStore(Path(td) / "state.json"),
            history=HistoryStore(Path(td) / "history.json"),
            queue=queue.Queue(),
            log=logging.getLogger("test"),
            focus_session=FocusSession(allowed_url="https://example.com/a",
                                       duration_min=45, ends_at=0.0),
            focus_lock=threading.RLock(),
        )
        return fake

    def test_focus_stop_click_queues_confirm_without_blocking(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_app(td)
            fake._focus_active = lambda: True
            with mock.patch("focusguard.app.message_box") as mb:
                FocusGuardApp._on_tray_focus_stop(fake)
            self.assertFalse(mb.called)
            self.assertEqual(fake.queue.get_nowait(), ("focus_stop_confirm", None))

    def test_focus_stop_click_ignored_when_inactive(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_app(td)
            fake._focus_active = lambda: False
            FocusGuardApp._on_tray_focus_stop(fake)
            with self.assertRaises(queue.Empty):
                fake.queue.get_nowait()

    def test_exit_click_queues_confirm(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_app(td)
            with mock.patch("focusguard.app.message_box") as mb:
                FocusGuardApp._on_tray_exit(fake)
            self.assertFalse(mb.called)
            self.assertEqual(fake.queue.get_nowait(), ("exit_confirm", None))


class ConfirmHandlerTests(unittest.TestCase):
    def make_app(self, td, *, active=True):
        fake = make_focus_fake(td, session=active)
        fake.history = mock.Mock()
        fake.history.today_total.return_value = 3
        fake.modal_dialog = None
        fake.focus_dialog = None
        fake.daily_dialog = None
        fake.root = None
        fake._open_confirm = lambda **kw: FocusGuardApp._open_confirm(fake, **kw)
        return fake

    def open_with_dialog(self, fake, handler):
        captured = {}

        class FakeDialog:
            def __init__(self, root, **kwargs):
                captured.update(kwargs)

            def _bring_to_front(self):
                captured["brought"] = True

            def force_close(self):
                pass

        with mock.patch("focusguard.app.ConfirmDialog", FakeDialog):
            handler(fake)
        return captured

    def test_focus_stop_confirm_yes_stops_and_no_continues(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_app(td)
            kw = self.open_with_dialog(fake, FocusGuardApp._handle_focus_stop_confirm)
            self.assertTrue(fake.modal_open.is_set())
            self.assertTrue(fake.suspend_refocus.is_set())
            self.assertIn("结束专注", kw["title"])
            # Dialog dismissed as "否": callbacks clear the modal flags only.
            kw["on_close"]()
            self.assertFalse(fake.modal_open.is_set())
            self.assertFalse(fake.suspend_refocus.is_set())
            self.assertIsNone(fake.modal_dialog)
            with self.assertRaises(queue.Empty):
                fake.queue.get_nowait()

            fake.modal_dialog = None
            kw = self.open_with_dialog(fake, FocusGuardApp._handle_focus_stop_confirm)
            kw["on_close"]()
            kw["on_yes"]()
            self.assertEqual(fake.queue.get_nowait(), ("focus_stop", "manual"))
            self.assertEqual(fake.focus_session.violations, 0)

    def test_exit_confirm_yes_requests_exit(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_app(td)
            kw = self.open_with_dialog(fake, FocusGuardApp._handle_exit_confirm)
            self.assertIn("停止专注守卫", kw["title"])
            self.assertIn("3 次冲动", kw["message"])
            kw["on_close"]()
            kw["on_yes"]()
            self.assertEqual(fake.queue.get_nowait(), ("exit", None))

    def test_second_click_brings_existing_dialog_forward(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_app(td)
            kw = self.open_with_dialog(fake, FocusGuardApp._handle_exit_confirm)
            fake.modal_dialog._bring_to_front = mock.Mock()
            FocusGuardApp._handle_exit_confirm(fake)
            self.assertTrue(fake.modal_dialog._bring_to_front.called)
            kw["on_close"]()


class FocusTickExemptionTests(unittest.TestCase):
    def run_tick(self, fake, *, pid, shell_chrome=False, proc="notepad.exe",
                 title="Untitled - Notepad", cls="Notepad"):
        timer = ViolationTimer(grace=0.0)
        reader = mock.Mock()
        reader.read.return_value = None
        patches = [
            mock.patch("focusguard.winapi.get_foreground_window", return_value=0x2222),
            mock.patch("focusguard.winapi.is_window", return_value=True),
            mock.patch("focusguard.winapi.window_pid", return_value=pid),
            mock.patch("focusguard.winapi.is_shell_chrome_window", return_value=shell_chrome),
            mock.patch("focusguard.winapi.process_name", return_value=proc),
            mock.patch("focusguard.winapi.window_text", return_value=title),
            mock.patch("focusguard.winapi.class_name", return_value=cls),
        ]
        for p in patches:
            p.start()
        try:
            FocusGuardApp._focus_tick(fake, reader, timer)
            self.assertIsNone(timer._since)
            return timer
        finally:
            for p in patches:
                p.stop()

    def test_modal_open_pauses_detection_even_off_task(self):
        with tempfile.TemporaryDirectory() as td:
            fake = make_focus_fake(td)
            fake.modal_open.set()
            timer = self.run_tick(fake, pid=4242)
            self.assertRaises(queue.Empty, fake.queue.get_nowait)

    def test_suspend_refocus_pauses_detection(self):
        with tempfile.TemporaryDirectory() as td:
            fake = make_focus_fake(td)
            fake.suspend_refocus.set()
            timer = self.run_tick(fake, pid=4242)
            self.assertRaises(queue.Empty, fake.queue.get_nowait)

    def test_shell_chrome_tray_overflow_is_neutral(self):
        with tempfile.TemporaryDirectory() as td:
            fake = make_focus_fake(td)
            timer = self.run_tick(fake, pid=900, shell_chrome=True, proc="explorer.exe",
                                  title="系统托盘溢出窗口。", cls="TopLevelWindowForOverflowXamlIsland")
            self.assertRaises(queue.Empty, fake.queue.get_nowait)
            self.assertEqual(fake.focus_session.violations, 0)

    def test_idle_focus_mode_does_not_poll_browser_url(self):
        with tempfile.TemporaryDirectory() as td:
            fake = make_focus_fake(td, session=False)
            timer = ViolationTimer(grace=0.0)
            reader = mock.Mock()
            with mock.patch("focusguard.winapi.get_foreground_window", return_value=0x3333), \
                 mock.patch("focusguard.winapi.is_window", return_value=True), \
                 mock.patch("focusguard.winapi.window_pid", return_value=4242), \
                 mock.patch("focusguard.winapi.is_shell_chrome_window", return_value=False), \
                 mock.patch("focusguard.winapi.process_name", return_value="msedge.exe"), \
                 mock.patch("focusguard.winapi.window_text", return_value="Edge"):
                FocusGuardApp._focus_tick(fake, reader, timer)
            self.assertFalse(reader.read.called)
            self.assertRaises(queue.Empty, fake.queue.get_nowait)
            self.assertIsNone(timer._since)

    def test_other_app_still_triggers_after_grace(self):
        with tempfile.TemporaryDirectory() as td:
            fake = make_focus_fake(td)
            timer = ViolationTimer(grace=0.0)
            reader = mock.Mock()
            reader.read.return_value = None
            with mock.patch("focusguard.winapi.get_foreground_window", return_value=0x2222), \
                 mock.patch("focusguard.winapi.is_window", return_value=True), \
                 mock.patch("focusguard.winapi.window_pid", return_value=4242), \
                 mock.patch("focusguard.winapi.is_shell_chrome_window", return_value=False), \
                 mock.patch("focusguard.winapi.process_name", return_value="notepad.exe"), \
                 mock.patch("focusguard.winapi.window_text", return_value="Untitled - Notepad"), \
                 mock.patch("focusguard.winapi.class_name", return_value="Notepad"):
                FocusGuardApp._focus_tick(fake, reader, timer)
                FocusGuardApp._focus_tick(fake, reader, timer)
            kind, payload = fake.queue.get_nowait()
            self.assertEqual(kind, "focus_violation")
            self.assertEqual(payload["process"], "notepad.exe")
            self.assertEqual(payload["cls"], "Notepad")


class QueuedViolationWhileModalTests(unittest.TestCase):
    def test_queued_violation_dropped_while_confirm_dialog_open(self):
        with tempfile.TemporaryDirectory() as td:
            fake = make_focus_fake(td)
            fake.popup = SimpleNamespace(is_active=False, show=mock.Mock())
            fake.stats = SimpleNamespace(today=0)
            fake.history = mock.Mock()
            fake.modal_open.set()
            FocusGuardApp._handle_focus_violation(fake, {
                "process": "explorer.exe", "cls": "TopLevelWindowForOverflowXamlIsland",
                "title": "系统托盘溢出窗口。", "url": "", "at": "19:36:42",
            })
            self.assertFalse(fake.popup.show.called)
            self.assertFalse(fake.history.record.called)
            self.assertEqual(fake.focus_session.violations, 0)

    def test_violation_counts_when_no_modal(self):
        with tempfile.TemporaryDirectory() as td:
            fake = make_focus_fake(td)
            fake.popup = SimpleNamespace(is_active=False, show=mock.Mock())
            fake.stats = SimpleNamespace(today=0)
            fake.history = mock.Mock()
            fake.popup_active = threading.Event()
            fake.log = logging.getLogger("test")
            fake.queue = queue.Queue()
            fake.debug = False
            fake._save_focus_locked = lambda: None
            FocusGuardApp._handle_focus_violation(fake, {
                "process": "notepad.exe", "cls": "Notepad",
                "title": "Untitled - Notepad", "url": "", "at": "19:36:42",
            })
            self.assertTrue(fake.popup.show.called)
            self.assertEqual(fake.focus_session.violations, 1)
            self.assertEqual(fake.popup.show.call_args.kwargs["context"], "focus")


class DailyAppHandlerTests(unittest.TestCase):
    def make(self, td, **cfg_kw):
        opts = {"enabled": True, "grace_seconds": 0}
        opts.update(cfg_kw)
        cfg = DailyConfig(**opts).normalized()
        fake = SimpleNamespace(
            daily_config=cfg,
            daily=DailyEngine(cfg),
            data_dir=Path(td),
            popup=SimpleNamespace(
                is_active=False, context="", show=mock.Mock(), question=None,
                close_force=mock.Mock(),
            ),
            popup_active=threading.Event(),
            modal_open=threading.Event(),
            suspend_refocus=threading.Event(),
            daily_dialog_open=threading.Event(),
            focus_dialog_open=threading.Event(),
            daily_dialog=None,
            focus_dialog=None,
            modal_dialog=None,
            stats=SimpleNamespace(today=0),
            history=mock.Mock(),
            log=logging.getLogger("test"),
            debug=False,
            queue=queue.Queue(),
            _refresh_tray_menu=mock.Mock(),
            _notify=mock.Mock(),
        )
        fake._focus_active = lambda: False
        fake._daily_prompt_allowed = lambda: FocusGuardApp._daily_prompt_allowed(fake)
        fake._apply_daily_config = lambda cfg, **kw: FocusGuardApp._apply_daily_config(fake, cfg, **kw)
        return fake

    def test_daily_entry_shows_animated_prompt_popup(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td, anim_mode="pop", anim_speed="fast")
            payload = {
                "kind": "entry", "key": ("web", 5, "www.bilibili.com"), "hwnd": 5,
                "label": "www.bilibili.com", "process": "msedge.exe",
                "title": "bilibili", "url": "https://www.bilibili.com/", "at": "10:00:00",
            }
            FocusGuardApp._handle_daily_entry(fake, payload)
            self.assertTrue(fake.popup_active.is_set())
            fake.history.record.assert_any_call("daily_entries", 1)
            fake.history.set_last_reminder.assert_called_once()
            kwargs = fake.popup.show.call_args.kwargs
            self.assertEqual(kwargs["context"], "daily_entry")
            self.assertEqual(kwargs["prompt_text"], ENTRY_PROMPT_TEXT)
            self.assertEqual(kwargs["prompt_mode"], "pop")
            self.assertEqual(kwargs["prompt_speed"], "fast")
            self.assertIn("www.bilibili.com", kwargs["title"])

    def test_daily_entry_cancels_pending_when_popup_busy(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td)
            info = ForegroundInfo(hwnd=100, proc_name="notepad.exe", proc_path="c:\\n.exe", title="t")
            self.assertEqual(fake.daily.tick(info, 0, 1).action, "quiz_entry")
            fake.popup.is_active = True
            FocusGuardApp._handle_daily_entry(fake, {"label": "notepad", "hwnd": 100})
            self.assertFalse(fake.popup.show.called)
            self.assertFalse(fake.daily.has_pending())
            self.assertFalse(fake.popup_active.is_set())

    def test_daily_timer_popup_content(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td, timer_minutes=20)
            FocusGuardApp._handle_daily_timer(fake, {
                "kind": "timer", "key": ("app", 7), "hwnd": 7,
                "label": "notepad", "minutes": 20, "process": "notepad.exe",
                "title": "Untitled", "url": "", "at": "10:20:00",
            })
            self.assertTrue(fake.popup_active.is_set())
            fake.history.record.assert_any_call("daily_reminders", 1)
            kwargs = fake.popup.show.call_args.kwargs
            self.assertEqual(kwargs["context"], "daily_timer")
            self.assertIn("已经用了 20 分钟", kwargs["title"])
            self.assertIsNone(kwargs.get("prompt_text"))

    def test_denied_entry_when_disabled_or_focus_active(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td)
            fake.daily_config = replace(fake.daily_config, enabled=False)
            FocusGuardApp._handle_daily_entry(fake, {"label": "x"})
            self.assertFalse(fake.popup.show.called)
            self.assertFalse(fake.popup_active.is_set())
            fake.daily_config = replace(fake.daily_config, enabled=True)
            fake._focus_active = lambda: True
            FocusGuardApp._handle_daily_timer(fake, {"label": "x", "minutes": 10})
            self.assertFalse(fake.popup.show.called)

    def test_popup_solved_daily_entry_grants_admission(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td)
            info = ForegroundInfo(hwnd=100, proc_name="notepad.exe", proc_path="c:\\n.exe", title="t")
            fake.daily.tick(info, 0, 1)
            fake.popup = SimpleNamespace(context="daily_entry")
            fake.popup_active.set()
            with mock.patch("focusguard.app.winapi.is_window", return_value=True), \
                    mock.patch("focusguard.app.winapi.force_foreground") as force_fg:
                FocusGuardApp._on_popup_solved(fake)
                force_fg.assert_called_once_with(100)
            self.assertFalse(fake.popup_active.is_set())
            fake.history.record.assert_any_call("quizzes", 1)
            self.assertIn(("app", "c:\\n.exe"), fake.daily.admissions)
            self.assertEqual(fake.daily.tick(info, 1, 1).action, "allow")

    def test_popup_solved_daily_timer_revokes_and_exits(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td, timer_minutes=1)
            info = ForegroundInfo(hwnd=100, proc_name="notepad.exe", proc_path="c:\\n.exe", title="t")
            fake.daily.tick(info, 0, 1)
            fake.daily.approve_pending()
            decision = None
            for i in range(80):
                decision = fake.daily.tick(info, 1 + i, 1.0)
                if decision.action == "quiz_timer":
                    break
            self.assertEqual(decision.action, "quiz_timer")
            callbacks = []
            fake.root = SimpleNamespace(after=lambda ms, fn: callbacks.append(fn))
            fake._exit_daily_target = mock.Mock()
            fake.popup = SimpleNamespace(context="daily_timer")
            fake.popup_active.set()
            FocusGuardApp._on_popup_solved(fake)
            self.assertNotIn(("app", "c:\\n.exe"), fake.daily.admissions)
            self.assertEqual(len(callbacks), 1)
            callbacks[0]()
            fake._exit_daily_target.assert_called_once()
            self.assertEqual(fake._exit_daily_target.call_args[0][0]["hwnd"], 100)

    def test_apply_daily_config_toggle_and_persist(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td, enabled=False)
            cfg = DailyConfig(enabled=True, timer_minutes=30, anim_mode="sweep", anim_speed="slow")
            FocusGuardApp._apply_daily_config(fake, cfg, announce=True)
            self.assertTrue(fake.daily_config.enabled)
            self.assertTrue((Path(td) / "daily_config.json").exists())
            self.assertEqual(DailyConfig.load(Path(td) / "daily_config.json").timer_minutes, 30)
            self.assertTrue(fake._notify.called)
            self.assertIn("日常模式已开启", fake._notify.call_args[0][0])
            self.assertTrue(fake._refresh_tray_menu.called)

            # Disabling closes an on-screen daily popup and cancels pending work.
            fake.popup.is_active = True
            fake.popup.context = "daily_entry"
            fake.popup_active.set()
            FocusGuardApp._apply_daily_config(fake, replace(fake.daily_config, enabled=False))
            self.assertTrue(fake.popup.close_force.called)
            self.assertFalse(fake.popup_active.is_set())
            self.assertIn("日常模式已关闭", fake._notify.call_args[0][0])

    def test_toggle_handler_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td, enabled=False)
            FocusGuardApp._handle_daily_toggle(fake, True)
            self.assertTrue(fake.daily_config.enabled)
            self.assertEqual(fake._notify.call_count, 1)
            # Toggling to the same state does not spam another notification.
            FocusGuardApp._handle_daily_toggle(fake, True)
            self.assertEqual(fake._notify.call_count, 1)

    def test_daily_prompt_allowed_conditions(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make(td)
            fake._daily_prompt_allowed = lambda: FocusGuardApp._daily_prompt_allowed(fake)
            self.assertTrue(fake._daily_prompt_allowed())
            fake.popup_active.set()
            self.assertTrue(fake._daily_prompt_allowed())  # popup_active checked by caller
            fake.modal_open.set()
            self.assertFalse(fake._daily_prompt_allowed())
            fake.modal_open.clear()
            fake.suspend_refocus.set()
            self.assertFalse(fake._daily_prompt_allowed())


class FocusEndSoundTests(unittest.TestCase):
    def test_stopping_session_plays_sound_and_records(self):
        fake = SimpleNamespace(
            focus_lock=threading.RLock(),
            focus_session=FocusSession(
                allowed_url="https://example.com/a", started_at=time.time() - 130,
                duration_min=0, ends_at=0.0, violations=2,
            ),
            focus_restore_event=threading.Event(),
            _save_focus_locked=mock.Mock(),
            history=mock.Mock(),
            log=logging.getLogger("test"),
            _play_notification_sound=mock.Mock(),
            _refresh_tray_menu=mock.Mock(),
        )
        session, elapsed = FocusGuardApp._stop_focus_session(fake, "natural", completed=True)
        self.assertIsNotNone(session)
        self.assertGreaterEqual(elapsed, 2.0)
        fake._play_notification_sound.assert_called_once()
        fake.history.record.assert_any_call("focus_completed", 1)
        fake.history.record.assert_any_call("focus_sessions", 1)

    def test_focus_end_handlers_notify(self):
        session = FocusSession(allowed_url="https://example.com/a", duration_min=10)
        for handler, payload in (
            (FocusGuardApp._handle_focus_finished, {}),
            (FocusGuardApp._handle_focus_lost, {}),
            (FocusGuardApp._handle_focus_stop, "manual"),
        ):
            fake = SimpleNamespace(
                _focus_active=lambda: True,
                _stop_focus_session=mock.Mock(return_value=(session, 4.0)),
                _notify=mock.Mock(),
                log=logging.getLogger("test"),
            )
            handler(fake, payload)
            self.assertTrue(fake._notify.called, handler.__name__)


class PopupDismissTests(unittest.TestCase):
    """The × on the quiz popup skips the quiz and closes the triggering window."""

    def make_focus(self, td, *, allowed_hwnd=0x1111, trigger_hwnd=0x2222):
        fake = make_focus_fake(td)
        fake._focus_trigger_hwnd = trigger_hwnd
        fake._daily_trigger_payload = None
        fake.focus_session.allowed_hwnd = allowed_hwnd
        fake.popup = SimpleNamespace(context="focus")
        fake.popup_active.set()
        fake.history = mock.Mock()
        callbacks = []
        fake.callbacks = callbacks
        fake.root = SimpleNamespace(
            after=lambda ms, fn: callbacks.append((ms, fn)) or None
        )
        fake._request_close_window = lambda h, l, r: FocusGuardApp._request_close_window(fake, h, l, r)
        return fake

    def make_daily(self, td, **cfg_kw):
        opts = {"enabled": True, "grace_seconds": 0}
        opts.update(cfg_kw)
        cfg = DailyConfig(**opts).normalized()
        callbacks = []
        fake = SimpleNamespace(
            daily_config=cfg,
            daily=DailyEngine(cfg),
            popup=SimpleNamespace(context="daily_entry"),
            popup_active=threading.Event(),
            history=mock.Mock(),
            log=logging.getLogger("test"),
            root=SimpleNamespace(after=lambda ms, fn: callbacks.append((ms, fn))),
            _daily_trigger_payload=None,
        )
        fake.callbacks = callbacks
        fake._request_close_window = lambda h, l, r: FocusGuardApp._request_close_window(fake, h, l, r)
        return fake

    def test_dismiss_focus_closes_other_window_and_restores_page(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_focus(td)
            with mock.patch("focusguard.app.winapi.is_window", return_value=True), \
                    mock.patch("focusguard.app.winapi.request_close") as close, \
                    mock.patch("focusguard.app.winapi.minimize_window") as minimize:
                FocusGuardApp._on_popup_dismissed(fake)
                self.assertFalse(fake.popup_active.is_set())
                close.assert_called_once_with(0x2222)
                self.assertTrue(fake.focus_restore_event.is_set())
                self.assertEqual(fake.history.record.call_count, 0)
                self.assertEqual(fake._focus_trigger_hwnd, 0)
                # Refuses to close -> minimized after the grace delay.
                self.assertEqual(len(fake.callbacks), 1)
                self.assertEqual(fake.callbacks[0][0], 900)
                fake.callbacks[0][1]()
                minimize.assert_called_once_with(0x2222)

    def test_dismiss_focus_in_same_window_only_restores(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_focus(td, allowed_hwnd=0x2222, trigger_hwnd=0x2222)
            with mock.patch("focusguard.app.winapi.is_window", return_value=True), \
                    mock.patch("focusguard.app.winapi.request_close") as close:
                FocusGuardApp._on_popup_dismissed(fake)
            self.assertFalse(close.called)
            self.assertTrue(fake.focus_restore_event.is_set())
            self.assertFalse(fake.popup_active.is_set())

    def test_dismiss_daily_entry_cancels_and_closes_trigger_window(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_daily(td)
            info = ForegroundInfo(
                hwnd=100, root_hwnd=200, proc_name="notepad.exe",
                proc_path="c:\\n.exe", title="t",
            )
            decision = fake.daily.tick(info, 0, 1)
            self.assertEqual(decision.action, "quiz_entry")
            fake._daily_trigger_payload = dict(decision.payload)
            fake.popup_active.set()
            with mock.patch("focusguard.app.winapi.is_window", return_value=True), \
                    mock.patch("focusguard.app.winapi.request_close") as close:
                FocusGuardApp._on_popup_dismissed(fake)
            self.assertFalse(fake.popup_active.is_set())
            self.assertFalse(fake.daily.has_pending())
            self.assertEqual(fake.daily.admissions, {})
            self.assertEqual(fake.history.record.call_count, 0)
            close.assert_called_once_with(200)   # root owner, not the dialog
            # Returning to the app afterwards asks again: no admission was granted.
            self.assertEqual(fake.daily.tick(info, 1, 1).action, "quiz_entry")

    def test_dismiss_daily_timer_revokes_admission_and_exits(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_daily(td, timer_minutes=1)
            info = ForegroundInfo(
                hwnd=100, root_hwnd=200, proc_name="notepad.exe",
                proc_path="c:\\n.exe", title="t",
            )
            fake.daily.tick(info, 0, 1)
            fake.daily.approve_pending()
            decision = None
            for i in range(80):
                decision = fake.daily.tick(info, 1 + i, 1.0)
                if decision.action == "quiz_timer":
                    break
            self.assertEqual(decision.action, "quiz_timer")
            fake.popup.context = "daily_timer"
            fake.popup_active.set()
            fake._exit_daily_target = mock.Mock()
            with mock.patch("focusguard.app.winapi.is_window", return_value=True), \
                    mock.patch("focusguard.app.winapi.request_close"):
                FocusGuardApp._on_popup_dismissed(fake)
                self.assertFalse(fake.popup_active.is_set())
                self.assertNotIn(("app", "c:\\n.exe"), fake.daily.admissions)
                self.assertEqual(fake.history.record.call_count, 0)
                self.assertEqual(len(fake.callbacks), 1)
                fake.callbacks[0][1]()
                fake._exit_daily_target.assert_called_once()

    def test_dismiss_test_popup_only_closes_it(self):
        with tempfile.TemporaryDirectory() as td:
            fake = self.make_daily(td)
            fake.popup.context = "test"
            fake.popup_active.set()
            fake.history = mock.Mock()
            with mock.patch("focusguard.app.winapi.request_close") as close:
                FocusGuardApp._on_popup_dismissed(fake)
            self.assertFalse(fake.popup_active.is_set())
            self.assertFalse(close.called)
            self.assertEqual(fake.history.record.call_count, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
