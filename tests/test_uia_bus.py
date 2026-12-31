# -*- coding: utf-8 -*-
"""Tests for the single-thread UI Automation bus and its callers."""
import logging
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from focusguard import uia_bus
from focusguard.uia_bus import UiaBus, UiaTimeout, UiaUnavailable
from focusguard.browser import BrowserURLReader
from focusguard.detector import ChannelsDetector


class UiaBusTests(unittest.TestCase):
    def test_call_runs_on_worker_thread(self):
        bus = UiaBus(default_timeout=1.0, max_abandoned=2)
        seen = {}

        def job():
            seen["ident"] = threading.get_ident()
            seen["name"] = threading.current_thread().name
            return 21

        self.assertEqual(bus.call(job), 21)
        self.assertNotEqual(seen["ident"], threading.get_ident())
        self.assertEqual(seen["name"], "focusguard-uia")
        bus.reset()

    def test_exception_propagates_to_caller(self):
        bus = UiaBus(default_timeout=1.0, max_abandoned=2)

        def boom():
            raise ValueError("nope")

        with self.assertRaises(ValueError):
            bus.call(boom)
        bus.reset()

    def test_nested_call_runs_inline_on_worker(self):
        bus = UiaBus(default_timeout=1.0, max_abandoned=2)

        def inner():
            return "inner"

        def outer():
            return bus.call(inner) + "-outer"

        self.assertEqual(bus.call(outer), "inner-outer")
        bus.reset()

    def test_timeout_abandons_worker_and_next_call_gets_fresh_one(self):
        bus = UiaBus(default_timeout=0.05, max_abandoned=3)
        first_ident = {}

        def slow():
            first_ident["id"] = threading.get_ident()
            time.sleep(0.4)
            return "late"

        with self.assertRaises(UiaTimeout):
            bus.call(slow, timeout=0.05, label="slow-job")
        self.assertEqual(bus.generation(), 1)

        def quick():
            return threading.get_ident()

        second = bus.call(quick, timeout=1.0)
        self.assertNotEqual(second, first_ident["id"])
        bus.reset()

    def test_too_many_wedges_refuse_new_worker(self):
        bus = UiaBus(default_timeout=0.05, max_abandoned=1, cooldown=10.0)

        def slow():
            time.sleep(0.3)
            return 1

        with self.assertRaises(UiaTimeout):
            bus.call(slow, timeout=0.05)
        with self.assertRaises(UiaUnavailable):
            bus.call(lambda: 2, timeout=1.0)
        bus.reset()

    def test_bus_recovers_after_cooldown(self):
        bus = UiaBus(default_timeout=0.05, max_abandoned=1, cooldown=0.12)

        def slow():
            time.sleep(0.25)
            return 1

        with self.assertRaises(UiaTimeout):
            bus.call(slow, timeout=0.05)
        with self.assertRaises(UiaUnavailable):
            bus.call(lambda: 2, timeout=1.0)
        time.sleep(0.18)
        # Cooldown expired: a fresh worker is started and succeeds.
        self.assertEqual(bus.call(lambda: 3, timeout=1.0), 3)
        bus.reset()

    def test_success_resets_consecutive_wedge_counter(self):
        bus = UiaBus(default_timeout=0.05, max_abandoned=2, cooldown=10.0)

        def slow():
            time.sleep(0.2)
            return 1

        with self.assertRaises(UiaTimeout):
            bus.call(slow, timeout=0.05)
        self.assertEqual(bus.call(lambda: "ok", timeout=1.0), "ok")
        with self.assertRaises(UiaTimeout):
            bus.call(slow, timeout=0.05)
        # Counter was reset by the success, so the bus is not cooling down.
        self.assertEqual(bus.call(lambda: "ok2", timeout=1.0), "ok2")
        bus.reset()

    def test_default_timeout_is_used(self):
        bus = UiaBus(default_timeout=0.05, max_abandoned=2)

        def slow():
            time.sleep(0.3)
            return 1

        with self.assertRaises(UiaTimeout):
            bus.call(slow)
        bus.reset()


class BrowserReaderTimeoutTests(unittest.TestCase):
    def test_read_returns_none_when_uia_times_out(self):
        reader = BrowserURLReader(logging.getLogger("test"))
        with mock.patch("focusguard.browser.uia_bus.call", side_effect=UiaTimeout("x")):
            self.assertIsNone(reader.read(123))

    def test_read_returns_none_on_unavailable_bus(self):
        reader = BrowserURLReader(logging.getLogger("test"))
        with mock.patch("focusguard.browser.uia_bus.call", side_effect=UiaUnavailable("x")):
            self.assertIsNone(reader.read(123))

    def test_read_backs_off_after_timeout(self):
        reader = BrowserURLReader(logging.getLogger("test"))
        calls = []

        def fake_call(fn, timeout=None, label="uia"):
            calls.append(label)
            if len(calls) == 1:
                raise UiaTimeout("slow")
            return "https://chat.deepseek.com/"

        with mock.patch("focusguard.browser.uia_bus.call", side_effect=fake_call), \
                mock.patch("focusguard.browser.time.monotonic", return_value=100.0):
            self.assertIsNone(reader.read(55))
            # Within the backoff window the bus is not touched again.
            self.assertIsNone(reader.read(55))
            self.assertEqual(len(calls), 1)
        with mock.patch("focusguard.browser.uia_bus.call", side_effect=fake_call), \
                mock.patch("focusguard.browser.time.monotonic", return_value=100.0 + 20.0):
            self.assertEqual(reader.read(55), "https://chat.deepseek.com/")
        self.assertEqual(len(calls), 2)

    def test_cache_is_dropped_when_worker_generation_changes(self):
        reader = BrowserURLReader(logging.getLogger("test"))
        ctrl_a, ctrl_b = object(), object()
        reader._find_omnibox = mock.Mock(side_effect=[ctrl_a, ctrl_b])
        reader._value_of = mock.Mock(return_value="https://chat.deepseek.com/")
        with mock.patch("focusguard.browser.winapi.is_window", return_value=True), \
                mock.patch("focusguard.browser.uia_bus.generation", return_value=0):
            self.assertEqual(reader.read(10), "https://chat.deepseek.com/")
            self.assertEqual(reader.read(10), "https://chat.deepseek.com/")
            self.assertEqual(reader._find_omnibox.call_count, 1)
            # Same window, new worker generation: stale control must be dropped.
            with mock.patch("focusguard.browser.uia_bus.generation", return_value=1):
                self.assertEqual(reader.read(10), "https://chat.deepseek.com/")
            self.assertEqual(reader._find_omnibox.call_count, 2)


class DetectorBusTests(unittest.TestCase):
    def make_detector(self):
        return ChannelsDetector(logging.getLogger("test"), ttl=0.0)

    def test_scan_runs_uia_job_through_bus(self):
        det = self.make_detector()
        cand = SimpleNamespace(
            hwnd=111, kind="view", process="wechatappex.exe",
            cls="Chrome_WidgetWin_0", title="x",
        )
        with mock.patch("focusguard.detector.winapi.enum_wechat_candidates", return_value=[cand]), \
                mock.patch.object(det, "_uia_is_channels", return_value=True) as check:
            hits = det.scan()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["method"], "uia")
        self.assertTrue(check.called)

    def test_scan_survives_uia_timeout(self):
        det = self.make_detector()
        cand = SimpleNamespace(
            hwnd=222, kind="view", process="wechatappex.exe",
            cls="Chrome_WidgetWin_0", title="x",
        )
        with mock.patch("focusguard.detector.winapi.enum_wechat_candidates", return_value=[cand]), \
                mock.patch("focusguard.detector.uia_bus.call", side_effect=UiaTimeout("slow")):
            hits = det.scan()
        self.assertEqual(hits, [])

    def test_scan_logs_when_bus_unavailable(self):
        det = self.make_detector()
        cand = SimpleNamespace(
            hwnd=333, kind="view", process="wechatappex.exe",
            cls="Chrome_WidgetWin_0", title="x",
        )
        with mock.patch("focusguard.detector.winapi.enum_wechat_candidates", return_value=[cand]), \
                mock.patch("focusguard.detector.uia_bus.call", side_effect=UiaUnavailable("cooling")), \
                self.assertLogs("test", level="WARNING") as cm:
            hits = det.scan()
        self.assertEqual(hits, [])
        self.assertTrue(any("UI Automation" in line for line in cm.output))
        # Second failure inside the 30s throttle does not spam the log again.
        with mock.patch("focusguard.detector.winapi.enum_wechat_candidates", return_value=[cand]), \
                mock.patch("focusguard.detector.uia_bus.call", side_effect=UiaUnavailable("cooling")):
            det.scan()
        self.assertEqual(det._last_unavailable_log > 0, True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
