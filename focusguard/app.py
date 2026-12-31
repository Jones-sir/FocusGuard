# -*- coding: utf-8 -*-
"""FocusGuard application wiring: hidden tray icon, scanner thread, quiz popup."""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import logging
import logging.handlers
import os
import queue
import sys
import threading
import time
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from typing import Optional

from . import APP_ID, APP_NAME, __version__
from . import browser, sound, winapi
from .confirm_dialog import ConfirmDialog
from .daily import (
    ENTRY_PROMPT_TEXT,
    DailyConfig,
    DailyEngine,
    ForegroundInfo,
    is_system_exempt_process,
)
from .daily_dialog import DailySettingsDialog
from .detector import ChannelsDetector
from .focus import FocusSession, ViolationTimer, display_url, normalize_url, urls_match
from .focus_dialog import FocusDialog
from .popup import QuizPopup
from .quiz import QuizEngine
from .state import HistoryStore, StatsStore

MUTEX_NAME = "Local\\FocusGuard_SingleInstance_v1"
ERROR_ALREADY_EXISTS = 183
MB_OK = 0x0
MB_YESNO = 0x4
MB_ICONWARNING = 0x30
MB_ICONINFORMATION = 0x40
MB_ICONERROR = 0x10
MB_TOPMOST = 0x40000
MB_SETFOREGROUND = 0x10000
IDYES = 6

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
_kernel32.CreateMutexW.restype = wt.HANDLE
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL


def app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    p = Path(base) / "FocusGuard"
    p.mkdir(parents=True, exist_ok=True)
    return p


def resource_path(rel: str) -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / rel
    return Path(__file__).resolve().parent.parent / rel


def message_box(text: str, title: str = APP_NAME, flags: int = MB_OK) -> int:
    try:
        return int(ctypes.windll.user32.MessageBoxW(None, text, title, flags))
    except Exception:
        return 0


def acquire_single_instance() -> Optional[int]:
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    err = ctypes.get_last_error()
    if handle and err == ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)
        return None
    return handle


def setup_logging(data_dir: Path, debug: bool) -> logging.Logger:
    logger = logging.getLogger("focusguard")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return logger
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    try:
        fh = logging.handlers.RotatingFileHandler(
            data_dir / "focusguard.log", maxBytes=512 * 1024, backupCount=2, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except Exception:
        pass
    if debug and sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


def load_tray_image():
    """Load the 256px icon; fall back to a plainly drawn green glyph."""
    from PIL import Image, ImageDraw

    path = resource_path("assets/icon.png")
    try:
        im = Image.open(path).convert("RGBA")
        return im.resize((64, 64), Image.LANCZOS)
    except Exception:
        im = Image.new("RGBA", (64, 64), (22, 163, 74, 255))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(22, 163, 74, 255))
        d.text((22, 18), "专", fill=(255, 255, 255, 255))
        return im


class FocusGuardApp:
    POLL_INTERVAL_S = 0.30
    FOCUS_POLL_S = 0.33
    FOCUS_GRACE_S = 1.5
    DAILY_POLL_S = 0.30
    WEEKLY_CHECK_S = 30.0

    def __init__(
        self,
        debug: bool = False,
        test_popup: bool = False,
        initial_focus_url: str = "",
        initial_focus_minutes: int = 45,
        initial_daily: bool = False,
    ):
        winapi.enable_dpi_awareness()
        self.data_dir = app_data_dir()
        self.debug = debug
        self.test_popup = test_popup
        self._initial_focus_url = normalize_url(initial_focus_url or "")
        self._initial_focus_minutes = max(0, int(initial_focus_minutes))
        self._initial_daily = bool(initial_daily)
        self.log = setup_logging(self.data_dir, debug)
        self.stats = StatsStore(self.data_dir / "state.json")
        self.history = HistoryStore(self.data_dir / "history.json")
        self.queue: "queue.Queue[tuple]" = queue.Queue()
        self.stop_event = threading.Event()
        self.popup_active = threading.Event()
        self.suspend_refocus = threading.Event()
        self.focus_dialog_open = threading.Event()
        self.daily_dialog_open = threading.Event()
        self.focus_restore_event = threading.Event()
        self.tray_ready = threading.Event()
        self.exit_requested = False
        # App-owned modal confirm dialog (end focus / exit guard).  While it is
        # open the focus monitor is paused and the quiz popup is suppressed, so
        # the two can never fight over focus.
        self.modal_open = threading.Event()
        self.modal_dialog: Optional[ConfirmDialog] = None
        self.icon = None
        self.tray_thread: Optional[threading.Thread] = None
        self.scanner_thread: Optional[threading.Thread] = None
        self.focus_thread: Optional[threading.Thread] = None
        self.daily_thread: Optional[threading.Thread] = None
        self.focus_dialog: Optional[FocusDialog] = None
        self.daily_dialog: Optional[DailySettingsDialog] = None
        self._poll_job = None
        self._weekly_check_at = 0.0
        self._focus_resume_announced = True
        # Protected by focus_lock: current session, last observed browser info.
        self.focus_lock = threading.RLock()
        self.focus_session: Optional[FocusSession] = None
        self.last_browser = (0, "", "", 0.0)   # hwnd, url, title, observed_at
        # Window that triggered the quiz currently on screen (for the × button).
        self._focus_trigger_hwnd = 0
        self._daily_trigger_payload: Optional[dict] = None
        # Daily mode state (config is replaced/changed on the Tk main thread).
        self.daily_config = DailyConfig.load(self.data_dir / "daily_config.json")
        self.daily = DailyEngine(self.daily_config, is_window_fn=winapi.is_window)

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_ID)
        self.engine = QuizEngine()
        self.popup = QuizPopup(
            self.root, self.engine, self._on_popup_solved, self.suspend_refocus,
            self._on_popup_dismissed,
        )
        self.detector = ChannelsDetector(self.log)
        self._load_focus_session()

    # -- focus session persistence ----------------------------------------
    def _focus_file(self) -> Path:
        return self.data_dir / "focus_session.json"

    def _load_focus_session(self) -> None:
        path = self._focus_file()
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            session = FocusSession.from_dict(data)
        except Exception:
            session = None
        if session is None or session.expired():
            try:
                path.unlink()
            except Exception:
                pass
            return
        if session.allowed_hwnd and not winapi.is_window(session.allowed_hwnd):
            session.allowed_hwnd = 0
        self.focus_session = session
        self._focus_resume_announced = False
        self.log.info(
            "恢复专注模式：白名单=%s 剩余=%s",
            display_url(session.allowed_url),
            "不限时" if session.unlimited else f"{session.remaining() // 60} 分钟",
        )

    def _save_focus_locked(self) -> None:
        path = self._focus_file()
        if self.focus_session is None:
            try:
                path.unlink()
            except Exception:
                pass
            return
        payload = json.dumps(self.focus_session.to_dict(), ensure_ascii=False, indent=2)
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    def _focus_active(self) -> bool:
        with self.focus_lock:
            return self.focus_session is not None

    # -- lifecycle ---------------------------------------------------------
    def run(self) -> int:
        self.log.info("==== %s v%s 启动 (pid=%d) ====", APP_NAME, __version__, os.getpid())
        self._start_tray()
        self._start_scanner()
        self._start_focus_monitor()
        self._start_daily_monitor()
        self._poll_job = self.root.after(80, self._poll)
        if self.test_popup:
            self.root.after(650, lambda: self.queue.put(("test", None)))
        if self._initial_focus_url:
            self.root.after(1000, self._start_cli_focus_session)
        if self._initial_daily:
            self.root.after(950, lambda: self.queue.put(("daily_toggle", True)))
        try:
            self.root.mainloop()
        finally:
            self.shutdown()
        return 0

    def _start_cli_focus_session(self) -> None:
        url = self._initial_focus_url
        if not url:
            return
        with self.focus_lock:
            lb_hwnd, lb_url, lb_title, _at = self.last_browser
        hint = lb_hwnd if (lb_url and urls_match(lb_url, url)) else 0
        self._start_focus_session(
            url, self._initial_focus_minutes, hwnd_hint=hint,
            title_hint=(lb_title if hint else ""),
        )

    def shutdown(self) -> None:
        self.stop_event.set()
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        try:
            self.popup.close_force()
        except Exception:
            pass
        if self.modal_dialog is not None:
            try:
                self.modal_dialog.force_close()
            except Exception:
                pass
            self.modal_dialog = None
        self.modal_open.clear()
        if self.daily_dialog is not None:
            try:
                self.daily_dialog.close()
            except Exception:
                pass
            self.daily_dialog = None
        self.daily_dialog_open.clear()
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
        if self.scanner_thread is not None:
            self.scanner_thread.join(timeout=1.5)
        if self.focus_thread is not None:
            self.focus_thread.join(timeout=1.5)
        if self.daily_thread is not None:
            self.daily_thread.join(timeout=1.5)
        if self.tray_thread is not None:
            self.tray_thread.join(timeout=1.0)
        self.log.info("==== %s 已停止 ====", APP_NAME)

    # -- tray --------------------------------------------------------------
    def _start_tray(self) -> None:
        import pystray

        menu = pystray.Menu(
            pystray.MenuItem("查看今日守护战绩", self._on_tray_status, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "开始专注模式…", self._on_tray_focus_start,
                enabled=lambda _item: not self._focus_active(),
            ),
            pystray.MenuItem(
                "结束专注模式…", self._on_tray_focus_stop,
                enabled=lambda _item: self._focus_active(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "开启日常模式", self._on_tray_daily_on,
                enabled=lambda _item: not self._daily_enabled(),
            ),
            pystray.MenuItem(
                "关闭日常模式", self._on_tray_daily_off,
                enabled=lambda _item: self._daily_enabled(),
            ),
            pystray.MenuItem("日常模式设置…", self._on_tray_daily_settings),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("查看上周专注周报", self._on_tray_weekly),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出守护…", self._on_tray_exit),
        )
        self.icon = pystray.Icon(APP_ID, load_tray_image(), f"{APP_NAME} · 正在守护", menu)

        def setup(icon):
            icon.visible = True
            time.sleep(0.35)
            if not self.stop_event.is_set():
                self.tray_ready.set()
                self._notify(
                    "专注守卫已在后台守护。\n"
                    "视频号会被立刻关闭并弹出答题提醒；\n"
                    "托盘右键还可开启「白名单专注模式」与「日常模式」。",
                    "专注守卫已启动",
                )

        def target():
            try:
                self.icon.run(setup=setup)
            except Exception as exc:  # keep core blocking alive even if tray fails
                self.log.exception("托盘图标启动失败：%s", exc)

        self.tray_thread = threading.Thread(target=target, name="focusguard-tray", daemon=True)
        self.tray_thread.start()

    def _refresh_tray_menu(self) -> None:
        if self.icon is not None:
            try:
                self.icon.update_menu()
            except Exception:
                pass

    def _notify(self, message: str, title: str = APP_NAME) -> None:
        if self.icon is None:
            return
        try:
            self.icon.notify(message, title)
        except Exception as exc:
            self.log.debug("通知气泡发送失败：%s", exc)

    def _on_tray_status(self, icon=None, item=None) -> None:
        d = self.history.day()
        impulses = d["channels"] + d["deviations"]
        last = self.history.last_reminder or self.stats.last_time or "暂无"
        lines = [
            f"今日拦下冲动 {impulses} 次（视频号 {d['channels']} · 专注走神 {d['deviations']}）",
            f"最近一次提醒：{last}",
            f"算对乘法题 {d['quizzes']} 道 · 专注 {d['focus_minutes']} 分钟",
        ]
        if d.get("daily_entries") or d.get("daily_reminders"):
            lines.append(
                f"日常模式：入口题 {d.get('daily_entries', 0)} 次 · "
                f"定时提醒 {d.get('daily_reminders', 0)} 次"
            )
        lines.append(f"累计拦截视频号：{self.stats.total} 次")
        with self.focus_lock:
            s = self.focus_session
        if s is not None:
            rem = s.remaining()
            rem_text = "不限时" if rem < 0 else f"剩余 {rem // 60:02d}:{rem % 60:02d}"
            lines.append(f"专注模式：进行中（{rem_text}）")
            lines.append(f"白名单：{display_url(s.allowed_url, 40)}")
        cfg = self.daily_config
        if cfg.enabled:
            timer_text = f"每 {cfg.timer_minutes} 分钟提醒" if cfg.timer_minutes > 0 else "定时提醒已关"
            lines.append(
                f"日常模式：已开启（{timer_text}；白名单 程序 {len(cfg.program_whitelist)} · "
                f"网址 {len(cfg.url_whitelist)}）"
            )
        else:
            lines.append("日常模式：未开启（托盘右键可开启或设置）")
        msg = "\n".join(lines) + "\n\n专注当下，去做正事。"
        self._notify(msg, "专注守卫 · 今日战绩")

    def _on_tray_weekly(self, icon=None, item=None) -> None:
        report = self.history.previous_week_report()
        if report:
            message_box(report, f"{APP_NAME} · 上周专注周报",
                        MB_OK | MB_ICONINFORMATION | MB_TOPMOST | MB_SETFOREGROUND)
        else:
            self._notify("上周还没有可回顾的记录。\n从今天开始，下一次周报会有你的第一笔数据。",
                         "专注守卫 · 上周专注周报")

    def _on_tray_focus_start(self, icon=None, item=None) -> None:
        self.queue.put(("focus_dialog", None))

    def _on_tray_focus_stop(self, icon=None, item=None) -> None:
        # Never block the tray thread with a dialog: hand off to the Tk main loop.
        if self._focus_active():
            self.queue.put(("focus_stop_confirm", None))

    def _on_tray_exit(self, icon=None, item=None) -> None:
        self.queue.put(("exit_confirm", None))

    def _daily_enabled(self) -> bool:
        try:
            return bool(self.daily_config.enabled)
        except Exception:
            return False

    def _on_tray_daily_on(self, icon=None, item=None) -> None:
        self.queue.put(("daily_toggle", True))

    def _on_tray_daily_off(self, icon=None, item=None) -> None:
        self.queue.put(("daily_toggle", False))

    def _on_tray_daily_settings(self, icon=None, item=None) -> None:
        self.queue.put(("daily_dialog", None))

    # -- scanner -----------------------------------------------------------
    def _start_scanner(self) -> None:
        self.scanner_thread = threading.Thread(
            target=self._scanner_loop, name="focusguard-scanner", daemon=True
        )
        self.scanner_thread.start()

    def _scanner_loop(self) -> None:
        cooldown_until = 0.0
        self.log.info("视频号监测线程已启动（轮询 %.0fms）", self.POLL_INTERVAL_S * 1000)
        while not self.stop_event.is_set():
            try:
                hits = self.detector.scan()
            except Exception as exc:
                self.log.exception("扫描窗口时出错：%s", exc)
                hits = []
            if hits:
                try:
                    results = self.detector.block(hits)
                except Exception as exc:
                    self.log.exception("关闭视频号时出错：%s", exc)
                    results = []
                closed_any = any(r.get("closed") for r in results)
                now = time.monotonic()
                if closed_any and now >= cooldown_until:
                    cooldown_until = now + 2.0
                    if self._focus_active():
                        # Focus mode's whitelist popup will take over; avoid stacking.
                        self.log.info("专注模式中：视频号已关闭，由白名单提醒接管")
                    elif not self.popup_active.is_set():
                        self.queue.put(("blocked", {"results": results, "at": time.strftime("%H:%M:%S")}))
            self.stop_event.wait(self.POLL_INTERVAL_S)

    # -- focus monitor (whitelist mode) -----------------------------------
    def _start_focus_monitor(self) -> None:
        self.focus_thread = threading.Thread(
            target=self._focus_loop, name="focusguard-focus", daemon=True
        )
        self.focus_thread.start()

    def _focus_loop(self) -> None:
        reader = browser.BrowserURLReader(self.log)
        timer = ViolationTimer(self.FOCUS_GRACE_S)
        last_err_log = 0.0
        self.log.info("专注模式监测线程已启动（轮询 %.0fms）", self.FOCUS_POLL_S * 1000)
        while not self.stop_event.is_set():
            try:
                self._focus_tick(reader, timer)
            except Exception as exc:
                now = time.monotonic()
                if now - last_err_log > 20.0:
                    last_err_log = now
                    self.log.debug("专注模式监测异常：%s", exc)
            self.stop_event.wait(self.FOCUS_POLL_S)

    def _focus_tick(self, reader: browser.BrowserURLReader, timer: ViolationTimer) -> None:
        if self.focus_dialog_open.is_set() or self.stop_event.is_set():
            return
        if self.modal_open.is_set() or self.suspend_refocus.is_set():
            # Our own confirm dialog is open: the user is talking to FocusGuard,
            # not slacking off.  Reset so no stale grace period survives.
            timer.reset()
            return
        fg = winapi.get_foreground_window()
        if not fg or not winapi.is_window(fg):
            return
        if winapi.window_pid(fg) == os.getpid():
            # Our hidden Tk root / own dialog can briefly hold the foreground
            # right after launch or after closing a dialog; never count it.
            timer.reset()
            return
        if winapi.is_shell_chrome_window(fg):
            # Taskbar / hidden-icons overflow flyout / Alt+Tab: the tray icon
            # lives inside the overflow panel, so opening it to reach FocusGuard
            # must not count as leaving the whitelist.
            timer.reset()
            return
        with self.focus_lock:
            session = self.focus_session
        if session is None:
            # Idle: do not poll the browser address bar.  UIA reads are the
            # expensive/fragile part (v1.2.1: idle reads wedged the shared
            # UIA bus while the user was just browsing).
            timer.reset()
            return
        proc = winapi.process_name(winapi.window_pid(fg))
        is_browser = browser.is_browser_process(proc)
        title = winapi.window_text(fg)
        now_wall = time.time()
        now_mono = time.monotonic()
        url: Optional[str] = None
        if is_browser:
            url = reader.read(fg)
            if url:
                with self.focus_lock:
                    self.last_browser = (fg, url, title, now_wall)
        if self.popup_active.is_set():
            return
        if self.focus_restore_event.is_set():
            self.focus_restore_event.clear()
            timer.reset()
            self._restore_focus(reader, session)
            return
        if session.allowed_hwnd and not winapi.is_window(session.allowed_hwnd):
            timer.reset()
            self.queue.put(("focus_lost", {"at": time.strftime("%H:%M:%S")}))
            return
        if session.expired(now_wall):
            timer.reset()
            self.queue.put(("focus_finished", {"at": time.strftime("%H:%M:%S")}))
            return

        on_task = bool(is_browser and url and urls_match(url, session.allowed_url))
        if on_task:
            with self.focus_lock:
                if self.focus_session is session:
                    if session.allowed_hwnd != fg:
                        session.allowed_hwnd = fg
                    if title and session.title != title:
                        session.title = title
                    session.on_task_seconds += self.FOCUS_POLL_S
        if timer.update(now_mono, on_task):
            with self.focus_lock:
                still_active = self.focus_session is session
            if still_active:
                self.queue.put(("focus_violation", {
                    "process": proc,
                    "cls": winapi.class_name(fg),
                    "title": title,
                    "url": display_url(url or "") if url else "",
                    "hwnd": fg,
                    "at": time.strftime("%H:%M:%S"),
                }))

    def _restore_focus(self, reader: browser.BrowserURLReader, session: FocusSession) -> None:
        """After the quiz is solved, bring the whitelisted page back to front."""
        target = session.allowed_hwnd
        if not target or not winapi.is_window(target):
            # Manual URL mode (or the original window handle became stale):
            # look for a browser window already showing the allowed URL.
            target = browser.find_browser_window(reader, session.allowed_url)
            if target:
                with self.focus_lock:
                    if self.focus_session is session:
                        session.allowed_hwnd = target
            else:
                self.log.warning("无法返回专注页面：没有找到显示白名单的浏览器窗口")
                return
        winapi.force_foreground(target)
        time.sleep(0.30)
        current = reader.read(target)
        if current and urls_match(current, session.allowed_url):
            self.log.info("答题后已切回专注页面 window=%#x url=%s", target, display_url(current))
            return
        self.log.info(
            "答题后同一窗口地址不符，正在导航回白名单：当前=%s 目标=%s",
            display_url(current or "（无法读取）"), display_url(session.allowed_url),
        )
        ok = browser.navigate(target, session.allowed_url)
        time.sleep(0.45)
        after = reader.read(target)
        self.log.info(
            "导航回专注页面 完成=%s 当前地址=%s",
            ok, display_url(after or "（无法读取）"),
        )

    # -- daily mode monitor -------------------------------------------------
    def _start_daily_monitor(self) -> None:
        self.daily_thread = threading.Thread(
            target=self._daily_loop, name="focusguard-daily", daemon=True
        )
        self.daily_thread.start()

    def _daily_loop(self) -> None:
        reader = browser.BrowserURLReader(self.log)
        last = time.monotonic()
        last_err = 0.0
        self.log.info("日常模式监测线程已启动（轮询 %.0fms）", self.DAILY_POLL_S * 1000)
        while not self.stop_event.is_set():
            now = time.monotonic()
            dt = min(max(0.0, now - last), 1.5)
            last = now
            try:
                self._daily_tick(reader, now, dt)
            except Exception as exc:
                if now - last_err > 20.0:
                    last_err = now
                    self.log.debug("日常模式监测异常：%s", exc)
            self.stop_event.wait(self.DAILY_POLL_S)

    def _daily_tick(self, reader: browser.BrowserURLReader, now_mono: float, dt: float) -> None:
        if self.stop_event.is_set():
            return
        if self.daily_dialog_open.is_set() or self.focus_dialog_open.is_set():
            return
        if self.modal_open.is_set() or self.suspend_refocus.is_set():
            return
        if not self.daily_config.enabled:
            return
        if self.popup_active.is_set():
            return
        if self._focus_active():
            # Focus mode is the stricter whitelist; pause daily checks (and
            # drop a pending daily prompt so it is re-evaluated afterwards).
            self.daily.cancel_pending()
            return
        fg = winapi.get_foreground_window()
        if not fg or not winapi.is_window(fg):
            return
        pid = winapi.window_pid(fg)
        if pid == os.getpid():
            self.daily.tick(ForegroundInfo(hwnd=fg, exempt=True), now_mono, dt)
            return
        proc = winapi.process_name(pid)
        proc_path = winapi.process_path(pid)
        if winapi.is_shell_chrome_window(fg) or is_system_exempt_process(proc):
            self.daily.tick(
                ForegroundInfo(hwnd=fg, proc_name=proc, proc_path=proc_path, exempt=True),
                now_mono, dt,
            )
            return
        title = winapi.window_text(fg)
        is_browser = browser.is_browser_process(proc)
        url = ""
        if is_browser:
            url = reader.read(fg) or ""
            if url:
                with self.focus_lock:
                    self.last_browser = (fg, url, title, time.time())
        info = ForegroundInfo(
            hwnd=fg,
            root_hwnd=winapi.get_root_owner(fg),
            proc_name=proc,
            proc_path=proc_path,
            title=title,
            is_browser=is_browser,
            url=url,
        )
        decision = self.daily.tick(info, now_mono, dt)
        if decision.action == "quiz_entry":
            self.queue.put(("daily_entry", decision.payload))
        elif decision.action == "quiz_timer":
            self.queue.put(("daily_timer", decision.payload))

    # -- main-thread event loop -------------------------------------------
    def _poll(self) -> None:
        self._poll_job = None
        if self.exit_requested:
            return
        # Safety net: the root window must never appear on screen or in the
        # taskbar.  If Tk ever maps it, withdraw it again immediately.
        try:
            if self.root.state() != "withdrawn":
                self.root.withdraw()
        except Exception:
            pass
        while True:
            try:
                kind, payload = self.queue.get_nowait()
            except queue.Empty:
                break
            if kind == "blocked":
                self._handle_blocked(payload)
            elif kind == "test":
                self._handle_test()
            elif kind == "focus_dialog":
                self._handle_focus_dialog()
            elif kind == "focus_violation":
                self._handle_focus_violation(payload)
            elif kind == "focus_finished":
                self._handle_focus_finished(payload)
            elif kind == "focus_lost":
                self._handle_focus_lost(payload)
            elif kind == "focus_stop":
                self._handle_focus_stop(payload)
            elif kind == "focus_stop_confirm":
                self._handle_focus_stop_confirm()
            elif kind == "daily_entry":
                self._handle_daily_entry(payload)
            elif kind == "daily_timer":
                self._handle_daily_timer(payload)
            elif kind == "daily_toggle":
                self._handle_daily_toggle(payload)
            elif kind == "daily_dialog":
                self._handle_daily_dialog()
            elif kind == "exit_confirm":
                self._handle_exit_confirm()
            elif kind == "exit":
                self._handle_exit()
                return
        # One-time weekly report and deferred focus-resume notification.
        if self.tray_ready.is_set():
            if (self.focus_session is not None and not self._focus_resume_announced):
                self._focus_resume_announced = True
                s = self.focus_session
                rem = s.remaining()
                rem_text = "不限时" if rem < 0 else f"剩余 {max(0, rem) // 60} 分钟"
                self.log.info("专注模式在启动后恢复：%s", display_url(s.allowed_url))
                self._notify(
                    f"专注模式已继续（{rem_text}）。\n白名单：{display_url(s.allowed_url, 44)}\n"
                    "离开白名单仍会弹出乘法题。",
                    "专注守卫 · 专注模式",
                )
                self._refresh_tray_menu()
            now_mono = time.monotonic()
            if now_mono >= self._weekly_check_at:
                self._weekly_check_at = now_mono + self.WEEKLY_CHECK_S
                report = self.history.maybe_weekly_report()
                if report:
                    self.log.info("发送上周专注周报")
                    self._notify(report, "专注守卫 · 上周专注周报")
        self._poll_job = self.root.after(60, self._poll)

    def _handle_blocked(self, payload: dict) -> None:
        if self.popup.is_active:
            return
        count = self.stats.bump()
        self.history.record("channels", 1)
        self.history.set_last_reminder()
        self.popup_active.set()
        self.log.info("触发视频号答题提醒：今日第 %d 次，%s", count, payload.get("at", ""))
        self.popup.show(today_count=count, test=False, dismiss_text="关闭弹窗")
        if self.debug and self.popup.question is not None:
            self.log.debug(
                "调试题目：%s 答案=%d", self.popup.question.text, self.popup.question.answer
            )

    def _handle_test(self) -> None:
        if self.popup.is_active:
            return
        self.popup_active.set()
        self.log.info("显示测试弹窗")
        self.popup.show(today_count=self.stats.today, test=True, dismiss_text="关闭弹窗")

    # -- daily mode UI handlers -------------------------------------------
    def _daily_prompt_allowed(self) -> bool:
        return (
            bool(self.daily_config.enabled)
            and not self.popup.is_active
            and not self.modal_open.is_set()
            and not self.suspend_refocus.is_set()
            and not self.daily_dialog_open.is_set()
            and not self._focus_active()
        )

    def _handle_daily_entry(self, payload: dict) -> None:
        if not self._daily_prompt_allowed():
            self.daily.cancel_pending()
            return
        self.popup_active.set()
        self.history.record("daily_entries", 1)
        self.history.set_last_reminder()
        label = (payload.get("label") or "").strip() or "这个应用"
        cfg = self.daily_config
        self._daily_trigger_payload = dict(payload)
        self.log.info(
            "日常模式入口题：%s（进程=%s 窗口=%r）",
            label, payload.get("process", "?"), (payload.get("title") or "")[:50],
        )
        self.popup.show(
            today_count=self.stats.today,
            test=False,
            context="daily_entry",
            eyebrow="● 日常模式 · 入口确认",
            title=f"进入「{label}」前，先算一道题",
            subtitle="算对这道题，就可以进入你想用的应用。误点进来的话，点右上角 ✕ 直接关掉它。",
            prompt_text=ENTRY_PROMPT_TEXT,
            prompt_mode=cfg.anim_mode,
            prompt_speed=cfg.anim_speed,
            footer="日常模式 · 入口题  ·  白名单内的程序与网址免题",
            button_text="交卷 · 进入应用",
            solved_text="答对了。带着目的去用它，而不是被它带着走。",
            dismiss_text="关掉这个窗口",
        )
        if self.debug and self.popup.question is not None:
            self.log.debug(
                "调试题目：%s 答案=%d", self.popup.question.text, self.popup.question.answer
            )

    def _handle_daily_timer(self, payload: dict) -> None:
        if not self._daily_prompt_allowed():
            self.daily.cancel_pending()
            return
        self.popup_active.set()
        self.history.record("daily_reminders", 1)
        self.history.set_last_reminder()
        label = (payload.get("label") or "").strip() or "这个应用"
        minutes = int(payload.get("minutes") or 0)
        self._daily_trigger_payload = dict(payload)
        self.log.info("日常模式定时提醒：%s 已累计使用 %d 分钟", label, minutes)
        self.popup.show(
            today_count=self.stats.today,
            test=False,
            context="daily_timer",
            eyebrow="● 日常模式 · 定时提醒",
            title=f"已经用了 {minutes} 分钟",
            subtitle=(
                f"你在「{label}」上已经累计停留 {minutes} 分钟。"
                "先算对下面这道题，然后退出这个应用，给注意力留一点空白。"
            ),
            footer=(
                f"日常模式 · 定时提醒（每 {self.daily_config.timer_minutes} 分钟）"
                "  ·  答题后退出应用"
            ),
            button_text="交卷 · 退出应用",
            solved_text="答对了。现在退出这个应用，去做你真正想做的事。",
            dismiss_text="关掉并退出",
        )
        if self.debug and self.popup.question is not None:
            self.log.debug(
                "调试题目：%s 答案=%d", self.popup.question.text, self.popup.question.answer
            )

    def _apply_daily_config(self, cfg: DailyConfig, *, save: bool = True, announce: bool = True) -> None:
        cfg = cfg.normalized()
        old = self.daily_config
        self.daily_config = cfg
        self.daily.update_config(cfg)
        if save:
            cfg.save(self.data_dir / "daily_config.json")
        self._refresh_tray_menu()
        if old.enabled and not cfg.enabled:
            if self.popup.is_active and getattr(self.popup, "context", "") in (
                "daily_entry", "daily_timer",
            ):
                self.popup.close_force()
                self.popup_active.clear()
            self.daily.cancel_pending()
        if announce and old.enabled != cfg.enabled:
            if cfg.enabled:
                timer_text = (
                    f"同一应用累计用满 {cfg.timer_minutes} 分钟会再弹题提醒"
                    if cfg.timer_minutes > 0 else "定时提醒已关闭"
                )
                grace_text = (
                    f"切到需答题的应用 {cfg.grace_seconds} 秒后才弹入口题"
                    if cfg.grace_seconds > 0 else "入口题立即弹出"
                )
                if cfg.block_scope == "blacklist":
                    scope_text = (
                        f"打开黑名单里的程序或网站前，先答一道乘法题"
                        f"（黑名单程序 {len(cfg.program_blacklist)} 个、网址 {len(cfg.url_blacklist)} 个）。\n"
                        "其余内容直接放行。"
                    )
                else:
                    scope_text = "打开非白名单程序或网站前，先答一道乘法题。"
                self._notify(
                    "日常模式已开启。\n"
                    f"{scope_text}\n"
                    f"{timer_text}；{grace_text}。",
                    "专注守卫 · 日常模式",
                )
                self.log.info(
                    "日常模式已开启：范围=%s 定时=%d 分钟 延迟=%d 秒 "
                    "白名单程序=%d 网址=%d 黑名单程序=%d 网址=%d 动画=%s/%s",
                    "只拦黑名单" if cfg.block_scope == "blacklist" else "全部拦截",
                    cfg.timer_minutes, cfg.grace_seconds,
                    len(cfg.program_whitelist), len(cfg.url_whitelist),
                    len(cfg.program_blacklist), len(cfg.url_blacklist),
                    cfg.anim_mode, cfg.anim_speed,
                )
            else:
                self._notify(
                    "日常模式已关闭。\n视频号拦截与专注模式照常守护。",
                    "专注守卫 · 日常模式",
                )
                self.log.info("日常模式已关闭")

    def _handle_daily_toggle(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self.daily_config.enabled == enabled:
            self._refresh_tray_menu()
            return
        self._apply_daily_config(replace(self.daily_config, enabled=enabled))

    def _handle_daily_dialog(self) -> None:
        if self.daily_dialog is not None:
            try:
                self.daily_dialog._bring_to_front()
            except Exception:
                pass
            return
        if self.focus_dialog is not None:
            try:
                self.focus_dialog._bring_to_front()
            except Exception:
                pass
            return
        if self.modal_dialog is not None:
            try:
                self.modal_dialog._bring_to_front()
            except Exception:
                pass
            return
        if self.popup.is_active:
            # Let the pending quiz finish first; settings would be covered by it.
            return
        self.daily_dialog_open.set()
        self.suspend_refocus.set()

        def cleanup() -> None:
            self.daily_dialog = None
            self.daily_dialog_open.clear()
            self.suspend_refocus.clear()

        def on_save(new_cfg: DailyConfig) -> None:
            cleanup()
            old_enabled = self.daily_config.enabled
            self._apply_daily_config(new_cfg)
            if old_enabled == new_cfg.enabled and new_cfg.enabled:
                timer_text = (
                    f"每 {new_cfg.timer_minutes} 分钟提醒"
                    if new_cfg.timer_minutes > 0 else "定时提醒关闭"
                )
                self._notify(
                    "日常模式设置已保存。\n"
                    f"白名单：程序 {len(new_cfg.program_whitelist)} 个 · "
                    f"网址 {len(new_cfg.url_whitelist)} 个；{timer_text}。",
                    "专注守卫 · 日常模式",
                )
            elif old_enabled == new_cfg.enabled and not new_cfg.enabled:
                self._notify("日常模式设置已保存（当前未开启）。", "专注守卫 · 日常模式")

        try:
            self.daily_dialog = DailySettingsDialog(
                self.root, self.daily_config, on_save, cleanup,
            )
        except Exception as exc:
            cleanup()
            self.log.exception("打开日常模式设置窗口失败：%s", exc)
            message_box(
                f"无法打开日常模式设置窗口：\n{exc}", APP_NAME,
                MB_OK | MB_ICONERROR | MB_TOPMOST | MB_SETFOREGROUND,
            )

    def _request_close_window(self, hwnd: int, label: str, reason: str) -> None:
        """Close ``hwnd``; if it refuses to close, minimize it after 0.9s."""
        if not hwnd or not winapi.is_window(hwnd):
            self.log.info("%s：目标窗口已不存在（%s）", reason, label)
            return
        winapi.request_close(hwnd)
        self.log.info("%s：已请求关闭 %s window=%#x", reason, label, hwnd)

        def ensure_gone() -> None:
            if winapi.is_window(hwnd):
                winapi.minimize_window(hwnd)
                self.log.info("%s：%s 未自行关闭，已最小化", reason, label)

        self.root.after(900, ensure_gone)

    def _exit_daily_target(self, payload: dict) -> None:
        """After the timed-reminder quiz is solved, close (or minimize) the app."""
        hwnd = int(payload.get("root_hwnd") or payload.get("hwnd") or 0)
        label = payload.get("label") or "应用"
        self._request_close_window(hwnd, label, "日常模式定时提醒")

    # -- focus mode UI handlers -------------------------------------------
    def _open_confirm(
        self,
        *,
        eyebrow: str,
        title: str,
        message: str,
        yes_text: str,
        no_text: str,
        on_yes,
        danger: bool = True,
    ) -> None:
        if self.modal_dialog is not None:
            self.modal_dialog._bring_to_front()
            return
        if self.daily_dialog is not None:
            try:
                self.daily_dialog._bring_to_front()
            except Exception:
                pass
            return
        if self.focus_dialog is not None:
            try:
                self.focus_dialog._bring_to_front()
            except Exception:
                pass
            return
        self.modal_open.set()
        self.suspend_refocus.set()

        def done() -> None:
            self.modal_dialog = None
            self.modal_open.clear()
            self.suspend_refocus.clear()

        try:
            self.modal_dialog = ConfirmDialog(
                self.root,
                eyebrow=eyebrow, title=title, message=message,
                yes_text=yes_text, no_text=no_text,
                on_yes=on_yes, on_close=done, danger=danger,
            )
        except Exception as exc:
            self.modal_dialog = None
            self.modal_open.clear()
            self.suspend_refocus.clear()
            self.log.exception("打开确认窗口失败：%s", exc)

    def _handle_focus_stop_confirm(self) -> None:
        if self.modal_dialog is not None:
            self.modal_dialog._bring_to_front()
            return
        with self.focus_lock:
            s = self.focus_session
        if s is None:
            return
        rem = s.remaining()
        remain_text = "当前不限时" if rem < 0 else f"已坚持 {int(s.elapsed_minutes())} 分钟，剩余 {max(0, rem) // 60} 分钟"

        def confirm_stop() -> None:
            self.log.info("用户从托盘菜单确认提前结束专注模式")
            self.queue.put(("focus_stop", "manual"))

        self._open_confirm(
            eyebrow="● 专注守卫 · 结束专注",
            title="确定要提前结束专注模式吗？",
            message=(
                f"{remain_text}；本次已偏离白名单 {s.violations} 次。\n"
                "提前结束不会计入「完整坚持」。"
            ),
            yes_text="是，结束专注",
            no_text="否，继续专注",
            on_yes=confirm_stop,
        )

    def _handle_exit_confirm(self) -> None:
        if self.modal_dialog is not None:
            self.modal_dialog._bring_to_front()
            return
        focus_note = ""
        if self._focus_active():
            focus_note = (
                "\n注意：当前专注模式仍在进行中。退出后它暂时不再拦截，"
                "下次启动专注守卫时会继续剩余时间。"
            )
        message = (
            f"今天已经帮你拦下 {self.history.today_total()} 次冲动。\n"
            "退出后将不再拦截。" + focus_note
        )

        def confirm_exit() -> None:
            self.log.info("用户从托盘菜单确认退出")
            self.queue.put(("exit", None))

        self._open_confirm(
            eyebrow="● 专注守卫 · 退出",
            title="确定要停止专注守卫吗？",
            message=message,
            yes_text="是，退出守护",
            no_text="否，继续守护",
            on_yes=confirm_exit,
        )

    def _handle_focus_dialog(self) -> None:
        if self.focus_dialog is not None:
            try:
                self.focus_dialog._bring_to_front()
            except Exception:
                pass
            return
        if self.daily_dialog is not None:
            try:
                self.daily_dialog._bring_to_front()
            except Exception:
                pass
            return
        if self.modal_dialog is not None:
            try:
                self.modal_dialog._bring_to_front()
            except Exception:
                pass
            return
        if self.focus_active_or_popup():
            message_box(
                "当前有专注模式正在进行，或答题窗尚未完成。\n请先完成答题；如需重新设置，请先从托盘结束当前专注。",
                APP_NAME, MB_OK | MB_ICONINFORMATION | MB_TOPMOST | MB_SETFOREGROUND,
            )
            return
        hwnd, url, title, observed_at = 0, "", "", 0.0
        try:
            helper = browser.BrowserURLReader(self.log)
            h2, u2, t2 = browser.foreground_browser(helper)
            if u2:
                hwnd, url, title, observed_at = h2, u2, t2, time.time()
        except Exception as exc:
            self.log.debug("读取当前浏览器地址失败：%s", exc)
        if not url:
            with self.focus_lock:
                hwnd, url, title, observed_at = self.last_browser
        self.focus_dialog_open.set()

        def on_start(norm_url: str, minutes: int) -> None:
            self.focus_dialog = None
            self.focus_dialog_open.clear()
            hwnd_hint = hwnd if (url and urls_match(url, norm_url)) else 0
            self._start_focus_session(norm_url, minutes, hwnd_hint=hwnd_hint, title_hint=title)

        def on_close() -> None:
            self.focus_dialog = None
            self.focus_dialog_open.clear()

        try:
            self.focus_dialog = FocusDialog(self.root, url, title, on_start, on_close)
        except Exception as exc:
            self.focus_dialog = None
            self.focus_dialog_open.clear()
            self.log.exception("打开专注设置窗口失败：%s", exc)
            message_box(f"无法打开专注设置窗口：\n{exc}", APP_NAME,
                        MB_OK | MB_ICONERROR | MB_TOPMOST | MB_SETFOREGROUND)

    def focus_active_or_popup(self) -> bool:
        return self._focus_active() or self.popup.is_active

    def _start_focus_session(
        self,
        norm_url: str,
        minutes: int,
        *,
        hwnd_hint: int = 0,
        title_hint: str = "",
        restored: bool = False,
    ) -> None:
        now = time.time()
        duration = max(0, int(minutes))
        ends_at = now + duration * 60.0 if duration > 0 else 0.0
        with self.focus_lock:
            existing = self.focus_session
            if existing is not None and not restored:
                self.log.info("替换已有专注模式：%s", display_url(existing.allowed_url))
            self.focus_session = FocusSession(
                allowed_url=norm_url,
                allowed_hwnd=hwnd_hint if (hwnd_hint and winapi.is_window(hwnd_hint)) else 0,
                started_at=now,
                ends_at=ends_at,
                duration_min=duration,
                title=title_hint or "",
            )
            self.focus_restore_event.clear()
            self._save_focus_locked()
            self._focus_resume_announced = True
        self.log.info(
            "专注模式开始：白名单=%s 时长=%s 分钟 hwnd=%#x",
            norm_url, "不限" if duration == 0 else duration, hwnd_hint,
        )
        if not restored:
            dur_text = "不限时" if duration == 0 else f"{duration} 分钟"
            self._notify(
                f"专注模式已开始（{dur_text}）。\n"
                f"白名单：{display_url(norm_url, 44)}\n"
                "离开白名单会弹出乘法题，答对后自动回到这一页。",
                "专注守卫 · 专注模式",
            )
        self._refresh_tray_menu()

    def _stop_focus_session(self, reason: str, completed: bool = False):
        with self.focus_lock:
            session = self.focus_session
            self.focus_session = None
            self.focus_restore_event.clear()
            self._save_focus_locked()
            self._focus_resume_announced = True
        if session is None:
            return None, 0.0
        elapsed = session.elapsed_minutes()
        minutes_int = int(round(elapsed))
        self.history.record("focus_sessions", 1)
        if completed:
            self.history.record("focus_completed", 1)
        if minutes_int > 0:
            self.history.record("focus_minutes", minutes_int)
        self.log.info(
            "专注模式结束（%s）：实际 %.1f 分钟，白名单偏离 %d 次",
            reason, elapsed, session.violations,
        )
        self._play_notification_sound()
        self._refresh_tray_menu()
        return session, elapsed

    def _play_notification_sound(self) -> None:
        try:
            ok = sound.play_notification_sound()
            if not ok:
                self.log.debug("提示音不可用（未播放）")
        except Exception as exc:
            self.log.debug("提示音播放异常：%s", exc)

    def _handle_focus_violation(self, payload: dict) -> None:
        if self.popup.is_active or not self._focus_active():
            return
        if self.modal_open.is_set() or self.suspend_refocus.is_set():
            # A confirm dialog opened after this violation was queued; the
            # deviation was just the user reaching for the tray. Drop it.
            self.log.info(
                "确认窗口打开中，忽略排队的偏离提醒：进程=%s 窗口=%r",
                payload.get("process", "?"), (payload.get("title") or "")[:60],
            )
            return
        with self.focus_lock:
            session = self.focus_session
            if session is None:
                return
            session.violations += 1
            violations = session.violations
            allowed = session.allowed_url
            self._save_focus_locked()
        self.history.record("deviations", 1)
        self.history.set_last_reminder()
        self.popup_active.set()
        self._focus_trigger_hwnd = int(payload.get("hwnd") or 0)
        self.log.info(
            "专注模式偏离白名单（第 %d 次）：进程=%s 窗口类=%s 窗口=%r 地址=%s",
            violations, payload.get("process", "?"), payload.get("cls", "?"),
            (payload.get("title") or "")[:60], payload.get("url") or "（非浏览器）",
        )
        self.popup.show(
            today_count=self.stats.today,
            test=False,
            context="focus",
            eyebrow="● 专注模式 · 白名单守护",
            title="离开了专注页面",
            subtitle="专注模式进行中：你切到了白名单之外。先算对这道题，再回到你的学习页面。",
            footer=f"白名单：{display_url(allowed, 42)}  ·  答题后自动返回",
            button_text="交卷 · 回到学习页",
            solved_text="答对了。现在回到你的学习页面，继续。",
            dismiss_text="关掉这个窗口",
        )
        if self.debug and self.popup.question is not None:
            self.log.debug(
                "调试题目：%s 答案=%d", self.popup.question.text, self.popup.question.answer
            )

    def _handle_focus_finished(self, payload: dict) -> None:
        if not self._focus_active():
            return
        session, elapsed = self._stop_focus_session("natural", completed=True)
        if session is None:
            return
        self._notify(
            f"专注模式完成！\n这次坚持了 {int(round(elapsed))} 分钟，走神 {session.violations} 次。\n"
            "休息一下，再决定下一件事。",
            "专注守卫 · 专注完成",
        )

    def _handle_focus_lost(self, payload: dict) -> None:
        if not self._focus_active():
            return
        session, elapsed = self._stop_focus_session("window-closed")
        if session is None:
            return
        self._notify(
            "白名单窗口已关闭，专注模式自动结束。\n"
            f"本次持续 {int(round(elapsed))} 分钟，走神 {session.violations} 次。\n"
            "下次请先打开学习页面，再开始专注。",
            "专注守卫 · 专注结束",
        )

    def _handle_focus_stop(self, payload) -> None:
        if not self._focus_active():
            return
        session, elapsed = self._stop_focus_session("manual")
        if session is None:
            return
        self._notify(
            f"已结束本次专注。\n坚持 {int(round(elapsed))} 分钟，期间走神 {session.violations} 次。",
            "专注守卫 · 专注结束",
        )

    def _handle_exit(self) -> None:
        self.exit_requested = True
        if self.modal_dialog is not None:
            try:
                self.modal_dialog.force_close()
            except Exception:
                pass
            self.modal_dialog = None
        self.modal_open.clear()
        if self.daily_dialog is not None:
            try:
                self.daily_dialog.close()
            except Exception:
                pass
            self.daily_dialog = None
        self.daily_dialog_open.clear()
        self.popup_active.clear()
        self.popup.close_force()
        try:
            self.root.quit()
        except Exception:
            pass

    def _on_popup_solved(self) -> None:
        context = getattr(self.popup, "context", "channels")
        self.popup_active.clear()
        if context in ("channels", "focus", "daily_entry", "daily_timer"):
            self.history.record("quizzes", 1)
        self.log.info("答题通过（%s），提醒窗已关闭；今日已拦截 %d 次", context, self.stats.today)
        if context == "focus":
            self._focus_trigger_hwnd = 0
            self.focus_restore_event.set()
        elif context == "daily_entry":
            self._daily_trigger_payload = None
            payload = self.daily.approve_pending()
            if payload:
                # The quiz window was foreground while it was open; once it is
                # destroyed Windows may hand focus back to whatever was active
                # before the user opened the target app.  Return focus to the
                # app they just unlocked so they land where they meant to be.
                target = int(payload.get("hwnd") or 0)
                if target and winapi.is_window(target):
                    winapi.force_foreground(target)
                self.log.info("日常模式：入口题通过，允许使用 %s", payload.get("label"))
        elif context == "daily_timer":
            self._daily_trigger_payload = None
            payload = self.daily.resolve_timer_pending()
            if payload:
                self.root.after(80, lambda p=payload: self._exit_daily_target(p))

    def _on_popup_dismissed(self) -> None:
        """The × was clicked: skip the quiz and close the window that triggered it."""
        context = getattr(self.popup, "context", "channels")
        self.popup_active.clear()
        self.log.info("答题弹窗点 × 跳过（%s），不计入答对", context)
        if context == "focus":
            hwnd = self._focus_trigger_hwnd
            self._focus_trigger_hwnd = 0
            with self.focus_lock:
                session = self.focus_session
            allowed = session.allowed_hwnd if session is not None else 0
            # If the deviation happened inside the whitelist window itself
            # (same tab navigated elsewhere), do not close that window;
            # _restore_focus navigates it back to the allowed page.
            if hwnd and hwnd != allowed and winapi.is_window(hwnd):
                self._request_close_window(hwnd, "偏离窗口", "专注模式")
            if session is not None:
                self.focus_restore_event.set()
            return
        if context == "daily_entry":
            payload = self._daily_trigger_payload or {}
            self._daily_trigger_payload = None
            self.daily.cancel_pending()
            hwnd = int(payload.get("root_hwnd") or payload.get("hwnd") or 0)
            self._request_close_window(hwnd, payload.get("label") or "应用", "日常模式入口题")
            return
        if context == "daily_timer":
            self._daily_trigger_payload = None
            payload = self.daily.resolve_timer_pending()
            if payload:
                self.root.after(80, lambda p=payload: self._exit_daily_target(p))


def _set_thread_excepthook(logger: logging.Logger) -> None:
    def hook(args):
        if args.exc_value is not None:
            logger.error(
                "线程 %s 未捕获异常",
                getattr(args.thread, "name", "?"),
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
    threading.excepthook = hook


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="FocusGuard", description="专注守卫：视频号拦截 + 白名单专注模式 + 日常模式")
    parser.add_argument("--test-popup", action="store_true", help="启动后立即显示一次测试弹窗")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")
    parser.add_argument("--focus-url", default="", help="启动后立即开启以此网址为白名单的专注模式")
    parser.add_argument("--focus-minutes", type=int, default=45, help="配合 --focus-url 使用的专注时长（分钟，0 为不限时）")
    parser.add_argument("--daily", action="store_true", help="启动后立即开启日常模式（使用已保存的白名单与设置）")
    parser.add_argument("--version", action="store_true", help="显示版本")
    args, _unknown = parser.parse_known_args(argv if argv is not None else sys.argv[1:])

    if args.version:
        text = f"{APP_NAME} {__version__}\n"
        try:
            if sys.stdout is not None:
                sys.stdout.write(text)
                sys.stdout.flush()
        except UnicodeEncodeError:
            try:
                sys.stdout.buffer.write(text.encode("utf-8"))
                sys.stdout.buffer.flush()
            except Exception:
                pass
        except Exception:
            pass
        return 0

    mutex = acquire_single_instance()
    if mutex is None:
        message_box(
            "专注守卫已经在后台运行。\n\n可以在系统托盘（隐藏图标）里找到它。",
            APP_NAME, MB_OK | MB_ICONINFORMATION | MB_TOPMOST | MB_SETFOREGROUND,
        )
        return 0

    app = None
    try:
        app = FocusGuardApp(
            debug=args.debug,
            test_popup=args.test_popup,
            initial_focus_url=args.focus_url,
            initial_focus_minutes=args.focus_minutes,
            initial_daily=args.daily,
        )
        _set_thread_excepthook(app.log)
        return app.run()
    except Exception as exc:
        logger = logging.getLogger("focusguard")
        logger.exception("启动失败：%s", exc)
        message_box(
            f"专注守卫启动失败：\n{exc}\n\n日志位于：{app_data_dir() / 'focusguard.log'}",
            APP_NAME, MB_OK | MB_ICONERROR | MB_TOPMOST | MB_SETFOREGROUND,
        )
        return 1
    finally:
        # Keep the mutex handle open for the entire process lifetime.
        if mutex:
            pass
