# -*- coding: utf-8 -*-
"""Single-thread UI Automation dispatcher.

The bundled ``uiautomation`` package keeps one process-wide COM client
(``_AutomationClient._instance``) and its controls are thread/apartment
affine.  Once several of our threads (video scanner, focus monitor, daily
monitor, dialogs) called into it, a call such as ``ElementFromHandle`` could
block forever inside one thread -- and that monitor then silently stopped
watching (v1.2.0 bug: focus mode hung on its first Edge read, so switching to
WeChat was never seen and the session never expired).

Every UI Automation operation therefore runs on one dedicated STA worker
thread, and callers wait with a deadline.  A job that misses its deadline
marks the worker as wedged, abandons it (daemon thread, capped at
``max_abandoned``) and lets the next call start a fresh worker with a fresh
COM client.
"""
from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
import time
from typing import Any, Callable, List, Optional

LOG = logging.getLogger("focusguard")

DEFAULT_TIMEOUT_S = 1.5
MAX_ABANDONED_WORKERS = 4
# After this many consecutive wedged workers the bus refuses work for a short
# while instead of disabling UI Automation for the rest of the process
# lifetime (v1.2.1 bug: four Edge timeouts permanently blinded Channels
# detection and focus/daily URL reads).
COOLDOWN_S = 12.0

_tls = threading.local()


class UiaTimeout(RuntimeError):
    """A UI Automation job exceeded its deadline (worker was abandoned)."""


class UiaUnavailable(RuntimeError):
    """Too many workers wedged already; refuse to spawn more."""


def _reset_vendor_client() -> None:
    """Drop uiautomation's COM singleton so the next worker builds its own."""
    mod = sys.modules.get("uiautomation")
    if mod is None:
        return
    cls = getattr(mod, "_AutomationClient", None)
    if cls is not None:
        try:
            cls._instance = None
        except Exception:
            pass


class _Worker:
    def __init__(self) -> None:
        self.jobs: "queue.Queue" = queue.Queue()
        self.abandoned = False
        self.thread = threading.Thread(
            target=self._run, name="focusguard-uia", daemon=True
        )
        self.thread.start()

    def _run(self) -> None:
        _tls.is_uia_worker = True
        try:
            # COINIT_APARTMENTTHREADED = 0x2; RPC_E_CHANGED_MODE is harmless.
            ctypes.windll.ole32.CoInitializeEx(None, 0x2)
        except Exception:
            pass
        while True:
            job = self.jobs.get()
            if job is None or self.abandoned:
                return
            fn, box, done = job
            try:
                box["result"] = fn()
            except BaseException as exc:  # deliver to the waiting caller
                box["error"] = exc
            finally:
                done.set()


class UiaBus:
    def __init__(
        self,
        default_timeout: float = DEFAULT_TIMEOUT_S,
        max_abandoned: int = MAX_ABANDONED_WORKERS,
        cooldown: float = COOLDOWN_S,
    ) -> None:
        self.default_timeout = default_timeout
        self.max_abandoned = max(1, int(max_abandoned))
        self.cooldown = max(0.0, float(cooldown))
        self._lock = threading.Lock()
        self._worker: Optional[_Worker] = None
        self._wedged: List[_Worker] = []
        self._abandoned = 0
        self._consecutive = 0
        self._cooldown_until = 0.0

    def generation(self) -> int:
        """Number of abandoned workers; caches of thread-bound objects use it."""
        with self._lock:
            return self._abandoned

    def _worker_or_raise(self) -> _Worker:
        with self._lock:
            if self._worker is not None:
                return self._worker
            now = time.monotonic()
            if self._cooldown_until:
                if now < self._cooldown_until:
                    raise UiaUnavailable(
                        "UI Automation bus is cooling down after repeated timeouts"
                    )
                # Cooldown over: try one fresh worker; a success clears it.
                self._cooldown_until = 0.0
                self._consecutive = 0
            self._wedged = [w for w in self._wedged if w.thread.is_alive()]
            self._worker = _Worker()
            return self._worker

    def call(
        self,
        fn: Callable[[], Any],
        timeout: Optional[float] = None,
        label: str = "uia",
    ) -> Any:
        # Re-entrant use from inside a job (already on the worker thread).
        if getattr(_tls, "is_uia_worker", False):
            return fn()
        worker = self._worker_or_raise()
        done = threading.Event()
        box: dict = {}
        worker.jobs.put((fn, box, done))
        wait_s = self.default_timeout if timeout is None else timeout
        if not done.wait(wait_s):
            self._abandon(worker, label, wait_s)
            raise UiaTimeout(f"{label}: UI Automation call exceeded {wait_s:.1f}s")
        if "error" in box:
            raise box["error"]
        with self._lock:
            self._consecutive = 0
        return box.get("result")

    def _abandon(self, worker: _Worker, label: str, wait_s: float) -> None:
        with self._lock:
            if worker.abandoned:
                return
            worker.abandoned = True
            # Let the stuck worker exit as soon as its COM call finally returns.
            worker.jobs.put(None)
            self._abandoned += 1
            count = self._abandoned
            self._consecutive += 1
            self._wedged.append(worker)
            if self._worker is worker:
                self._worker = None
            cooling = self._consecutive >= self.max_abandoned
            if cooling:
                self._cooldown_until = time.monotonic() + self.cooldown
                self._consecutive = 0
            _reset_vendor_client()
        if cooling:
            LOG.warning(
                "UI Automation 连续超时（%s > %.1fs，累计第 %d 次），"
                "暂停 UIA 调用 %.1f 秒后自动重建（此前检测降级）",
                label, wait_s, count, self.cooldown,
            )
        else:
            LOG.warning(
                "UI Automation 调用超时（%s > %.1fs），已弃用卡住的线程并重建（第 %d/%d 次）",
                label, wait_s, count, self.max_abandoned,
            )

    def reset(self) -> None:
        """Test helper: stop the current worker and clear the counters."""
        with self._lock:
            if self._worker is not None:
                self._worker.abandoned = True
                self._worker.jobs.put(None)
                self._worker = None
            self._wedged.clear()
            self._abandoned = 0
            self._consecutive = 0
            self._cooldown_until = 0.0


bus = UiaBus()


def call(fn: Callable[[], Any], timeout: Optional[float] = None, label: str = "uia") -> Any:
    return bus.call(fn, timeout=timeout, label=label)


def generation() -> int:
    return bus.generation()
