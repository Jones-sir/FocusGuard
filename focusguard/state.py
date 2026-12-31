# -*- coding: utf-8 -*-
"""Tiny persistent counters for intercepted Channels attempts."""
from __future__ import annotations

import datetime as _dt
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional


class StatsStore:
    def __init__(self, path: Path, today_fn=None):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._today = today_fn or _dt.date.today
        self._date = self._today().isoformat()
        self._count = 0
        self._total = 0
        self.last_time = ""
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        today = self._today().isoformat()
        self._date = today
        self._count = int(data.get("count", 0)) if data.get("date") == today else 0
        self._total = int(data.get("total", 0)) if isinstance(data.get("total", 0), int) else 0
        self.last_time = str(data.get("last_time", ""))

    def _save(self) -> None:
        payload = {
            "date": self._date,
            "count": self._count,
            "total": self._total,
            "last_time": self.last_time,
        }
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    def bump(self, when: _dt.datetime | None = None) -> int:
        when = when or _dt.datetime.now()
        with self._lock:
            today = when.date().isoformat()
            if today != self._date:
                self._date = today
                self._count = 0
            self._count += 1
            self._total += 1
            self.last_time = when.strftime("%H:%M:%S")
            self._save()
            return self._count

    @property
    def today(self) -> int:
        with self._lock:
            today = self._today().isoformat()
            return self._count if today == self._date else 0

    @property
    def total(self) -> int:
        with self._lock:
            return self._total


_HISTORY_KEYS = (
    "channels",         # 视频号拦截次数
    "deviations",       # 专注模式偏离白名单次数
    "quizzes",          # 答对的乘法题数
    "focus_minutes",    # 专注分钟数
    "focus_sessions",   # 开始的专注时段数（结束时记账）
    "focus_completed",  # 坚持到时间自然结束的专注时段数
    "daily_entries",    # 日常模式入口题次数
    "daily_reminders",  # 日常模式定时提醒次数
)


class HistoryStore:
    """Per-day activity counters plus a once-per-week summary.

    Kept deliberately small: the UI never lists individual events, it only
    shows today's totals and one compact weekly report.
    """

    MAX_DAYS = 150

    def __init__(self, path: Path, today_fn: Optional[Callable[[], _dt.date]] = None):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._today = today_fn or _dt.date.today
        self._days: Dict[str, Dict[str, int]] = {}
        self._last_report_week = ""
        self.last_reminder = ""
        self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        raw_days = data.get("days")
        if isinstance(raw_days, dict):
            for day, stats in raw_days.items():
                if not isinstance(day, str) or not isinstance(stats, dict):
                    continue
                clean: Dict[str, int] = {}
                for key in _HISTORY_KEYS:
                    try:
                        value = int(stats.get(key, 0) or 0)
                    except Exception:
                        value = 0
                    if value > 0:
                        clean[key] = value
                if clean:
                    self._days[day] = clean
        self._last_report_week = str(data.get("last_report_week", "") or "")
        self.last_reminder = str(data.get("last_reminder", "") or "")

    def _save_locked(self) -> None:
        payload = {
            "days": self._days,
            "last_report_week": self._last_report_week,
            "last_reminder": self.last_reminder,
        }
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    # -- recording ---------------------------------------------------------
    def record(self, key: str, delta: int = 1, when: Optional[_dt.date] = None) -> None:
        if key not in _HISTORY_KEYS or not delta:
            return
        day = (when or self._today()).isoformat()
        with self._lock:
            bucket = self._days.setdefault(day, {})
            bucket[key] = int(bucket.get(key, 0)) + int(delta)
            if len(self._days) > self.MAX_DAYS:
                keep_from = (self._today() - _dt.timedelta(days=self.MAX_DAYS)).isoformat()
                for d in list(self._days):
                    if d < keep_from:
                        self._days.pop(d, None)
            self._save_locked()

    def set_last_reminder(self, when: Optional[_dt.datetime] = None) -> None:
        when = when or _dt.datetime.now()
        with self._lock:
            self.last_reminder = when.strftime("%H:%M:%S")
            self._save_locked()

    def day(self, when: Optional[_dt.date] = None) -> Dict[str, int]:
        key = (when or self._today()).isoformat()
        with self._lock:
            raw = self._days.get(key, {})
            return {k: int(raw.get(k, 0)) for k in _HISTORY_KEYS}

    def today_total(self, when: Optional[_dt.date] = None) -> int:
        d = self.day(when)
        return d["channels"] + d["deviations"]

    # -- weekly report -----------------------------------------------------
    @staticmethod
    def _week_bounds(today: _dt.date):
        monday = today - _dt.timedelta(days=today.isoweekday() - 1)
        return monday, monday + _dt.timedelta(days=6)

    def _aggregate_locked(self, start: _dt.date, end: _dt.date) -> Dict[str, int]:
        agg = {k: 0 for k in _HISTORY_KEYS}
        for day, stats in self._days.items():
            if start.isoformat() <= day <= end.isoformat():
                for k in _HISTORY_KEYS:
                    agg[k] += int(stats.get(k, 0) or 0)
        return agg

    @staticmethod
    def _has_activity(agg: Dict[str, int]) -> bool:
        return any(
            agg.get(k, 0) > 0
            for k in (
                "channels", "deviations", "quizzes", "focus_minutes",
                "focus_sessions", "daily_entries", "daily_reminders",
            )
        )

    @staticmethod
    def _format_report(agg: Dict[str, int], start: _dt.date, end: _dt.date) -> str:
        impulses = agg.get("channels", 0) + agg.get("deviations", 0)
        lines = [
            f"上周专注周报（{start.month}/{start.day}–{end.month}/{end.day}）",
            f"拦下冲动 {impulses} 次：视频号 {agg.get('channels', 0)} · 专注走神 {agg.get('deviations', 0)}",
            f"专注模式 {agg.get('focus_sessions', 0)} 次，完整坚持 {agg.get('focus_completed', 0)} 次，"
            f"共 {agg.get('focus_minutes', 0)} 分钟",
        ]
        entries = agg.get("daily_entries", 0)
        reminders = agg.get("daily_reminders", 0)
        if entries or reminders:
            lines.append(f"日常模式：入口题 {entries} 次 · 定时提醒 {reminders} 次")
        lines.extend([
            f"算对乘法题 {agg.get('quizzes', 0)} 道",
            "这一周，你比冲动快了一步。",
        ])
        return "\n".join(lines)

    def maybe_weekly_report(self, today: Optional[_dt.date] = None) -> Optional[str]:
        """Return last week's report once per ISO week, or None.

        On the very first run (no marker yet), the marker is initialized
        silently so a fresh install does not immediately claim a report.
        """
        today = today or self._today()
        monday, _sunday = self._week_bounds(today)
        prev_start = monday - _dt.timedelta(days=7)
        prev_end = monday - _dt.timedelta(days=1)
        y, w, _ = today.isocalendar()
        current_key = f"{y}-W{w:02d}"
        with self._lock:
            first_run = not self._last_report_week
            already = self._last_report_week == current_key
            if already:
                return None
            self._last_report_week = current_key
            self._save_locked()
            if first_run:
                return None
            agg = self._aggregate_locked(prev_start, prev_end)
        if not self._has_activity(agg):
            return None
        return self._format_report(agg, prev_start, prev_end)

    def previous_week_report(self, today: Optional[_dt.date] = None) -> Optional[str]:
        """Last week's report without consuming the weekly notification."""
        today = today or self._today()
        monday, _sunday = self._week_bounds(today)
        prev_start = monday - _dt.timedelta(days=7)
        prev_end = monday - _dt.timedelta(days=1)
        with self._lock:
            agg = self._aggregate_locked(prev_start, prev_end)
        if not self._has_activity(agg):
            return None
        return self._format_report(agg, prev_start, prev_end)
