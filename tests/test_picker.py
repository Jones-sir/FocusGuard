# -*- coding: utf-8 -*-
"""Tests for the click-to-pick helpers used by the daily-mode settings."""
import sys
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from focusguard import picker_dialog  # noqa: E402
from focusguard.daily import DailyConfig  # noqa: E402
from focusguard.daily_dialog import DailySettingsDialog  # noqa: E402
from focusguard.picker_dialog import (  # noqa: E402
    AppPickerDialog,
    UrlPickerDialog,
    extract_urls,
    list_browser_windows,
    list_running_apps,
    site_rule_url,
)


class ExtractUrlsTests(unittest.TestCase):
    def test_plain_and_scheme_less_urls(self):
        urls = extract_urls("https://www.bilibili.com/video/BV1xx?p=1 bilibili.com")
        self.assertEqual(
            urls,
            ["https://www.bilibili.com/video/BV1xx?p=1", "https://bilibili.com/"],
        )

    def test_strips_wrapping_punctuation_and_skips_prose(self):
        text = "看这个（https://example.com/study），还有 1.2 和 好的。 以及 v1.3.0"
        self.assertEqual(extract_urls(text), ["https://example.com/study"])

    def test_duplicates_removed_and_fragment_dropped(self):
        text = "chat.deepseek.com chat.deepseek.com/#top"
        self.assertEqual(extract_urls(text), ["https://chat.deepseek.com/"])

    def test_non_ascii_and_empty_input(self):
        self.assertEqual(extract_urls(""), [])
        self.assertEqual(extract_urls("中文，没有网址"), [])
        self.assertEqual(extract_urls("https://例子.测试/x"), [])

    def test_link_glued_to_chinese_prose(self):
        text = "看这个（https://example.com/study），还有 bilibili.com，不错"
        self.assertEqual(
            extract_urls(text),
            ["https://example.com/study", "https://bilibili.com/"],
        )

    def test_filenames_are_not_treated_as_urls(self):
        self.assertEqual(extract_urls("setup.exe main.py notes.txt"), [])


class SiteRuleUrlTests(unittest.TestCase):
    def test_strips_www_path_and_query(self):
        self.assertEqual(
            site_rule_url("https://www.bilibili.com/video/BV1xx?spm=1#t=3"),
            "bilibili.com",
        )
        self.assertEqual(site_rule_url("https://chat.deepseek.com/"), "chat.deepseek.com")

    def test_invalid_returns_empty(self):
        self.assertEqual(site_rule_url("not a url"), "")
        self.assertEqual(site_rule_url(""), "")


class ListRunningAppsTests(unittest.TestCase):
    def test_dedupes_processes_and_filters_noise(self):
        rows = [
            (101, 10, "微信"),
            (102, 11, "微信 · 第二个窗口"),
            (103, 12, "抖音"),
            (104, 13, ""),            # untitled helper window
            (105, 14, "Program Manager"),
            (106, 15, "开始"),
            (107, 16, "Search"),
            (108, 999, "专注守卫设置"),  # our own process
        ]
        procs = {
            10: "weixin.exe",
            11: "weixin.exe",
            12: "douyin.exe",
            13: "helper.exe",
            14: "explorer.exe",
            15: "startmenuexperiencehost.exe",
            16: "searchhost.exe",
            999: "focusguard.exe",
        }
        with mock.patch("focusguard.winapi.enum_visible_top_level", return_value=rows), \
                mock.patch("focusguard.winapi.is_shell_chrome_window",
                           side_effect=lambda h: h in (105, 106)), \
                mock.patch("focusguard.winapi.process_name",
                           side_effect=lambda pid: procs.get(pid, "")):
            apps = list_running_apps(exclude_pid=999)
        self.assertEqual(apps, [("douyin.exe", "抖音"), ("weixin.exe", "微信")])

    def test_enum_failure_returns_empty(self):
        with mock.patch("focusguard.winapi.enum_visible_top_level", side_effect=OSError("x")):
            self.assertEqual(list_running_apps(), [])


class ListBrowserWindowsTests(unittest.TestCase):
    def test_only_browser_windows_with_titles(self):
        rows = [
            (1, 10, "DeepSeek - 个人 - Microsoft Edge"),
            (2, 11, "记事本"),
            (3, 12, ""),
            (4, 13, "哔哩哔哩 (゜-゜)つロ - Google Chrome"),
        ]
        procs = {10: "msedge.exe", 11: "notepad.exe", 12: "msedge.exe", 13: "chrome.exe"}
        with mock.patch("focusguard.winapi.enum_visible_top_level", return_value=rows), \
                mock.patch("focusguard.winapi.process_name",
                           side_effect=lambda pid: procs[pid]):
            got = list_browser_windows()
        self.assertEqual(
            got,
            [(1, "msedge.exe", "DeepSeek - 个人 - Microsoft Edge"),
             (4, "chrome.exe", "哔哩哔哩 (゜-゜)つロ - Google Chrome")],
        )


class _TkCase(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self._orig_deiconify = tk.Toplevel.deiconify
        tk.Toplevel.deiconify = lambda self, *a, **k: None

    def tearDown(self):
        tk.Toplevel.deiconify = self._orig_deiconify
        try:
            self.root.destroy()
        except Exception:
            pass

    def pump_until(self, predicate, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                self.root.update()
            except tk.TclError:
                return
            if predicate():
                return
            time.sleep(0.02)


class AppPickerTests(_TkCase):
    def make(self, apps, on_choose=None, on_close=None):
        self.choices = []
        self.closes = []
        with mock.patch("focusguard.picker_dialog.winapi.get_root_window", return_value=0):
            return AppPickerDialog(
                self.root, None, apps,
                on_choose=on_choose or self.choices.append,
                on_close=on_close or (lambda: self.closes.append("closed")),
            )

    def test_lists_and_filters_running_apps(self):
        dlg = self.make([("weixin.exe", "微信"), ("douyin.exe", "抖音"), ("msedge.exe", "Edge")])
        self.assertEqual(dlg.listbox.size(), 3)
        self.assertEqual(dlg._values, ["weixin.exe", "douyin.exe", "msedge.exe"])

        dlg.query_var.set("抖")
        self.assertEqual(dlg.listbox.size(), 1)
        self.assertEqual(dlg._values, ["douyin.exe"])
        self.assertIn("显示 1 个", dlg.status_label.cget("text"))

        dlg.query_var.set("nomatch")
        self.assertEqual(dlg.listbox.size(), 0)
        self.assertIn("没有匹配", dlg.status_label.cget("text"))
        self.assertTrue(dlg._closed is False)

    def test_confirm_returns_selected_process_names_and_closes(self):
        dlg = self.make([("weixin.exe", "微信"), ("douyin.exe", "抖音")])
        dlg.listbox.selection_set(0)
        dlg.listbox.selection_set(1)
        dlg.confirm()
        self.assertEqual(self.choices, [["weixin.exe", "douyin.exe"]])
        self.assertEqual(self.closes, ["closed"])
        self.assertIsNone(dlg.win)
        self.assertTrue(dlg._closed)

    def test_confirm_without_selection_keeps_window_open(self):
        dlg = self.make([("weixin.exe", "微信")])
        dlg.confirm()
        self.assertEqual(self.choices, [])
        self.assertFalse(dlg._closed)
        self.assertIn("请先", dlg.status_label.cget("text"))

    def test_cancel_does_not_choose(self):
        dlg = self.make([("weixin.exe", "微信")])
        dlg.listbox.selection_set(0)
        dlg.cancel()
        self.assertEqual(self.choices, [])
        self.assertEqual(self.closes, ["closed"])
        self.assertTrue(dlg._closed)
        dlg.force_close()
        self.assertEqual(self.closes, ["closed"])

    def test_empty_app_list_explains_browse_option(self):
        dlg = self.make([])
        self.assertEqual(dlg.listbox.size(), 0)
        self.assertIn("浏览程序文件", dlg.status_label.cget("text"))

    def test_browse_adds_picked_exe_by_name(self):
        dlg = self.make([("weixin.exe", "微信")])
        with mock.patch("focusguard.picker_dialog.filedialog.askopenfilename",
                        return_value=r"C:\Apps\DouYin\DouYin.EXE"):
            dlg._browse()
        self.assertEqual(self.choices, [["douyin.exe"]])
        self.assertEqual(self.closes, ["closed"])

    def test_browse_cancel_changes_nothing(self):
        dlg = self.make([("weixin.exe", "微信")])
        with mock.patch("focusguard.picker_dialog.filedialog.askopenfilename", return_value=""):
            dlg._browse()
        self.assertEqual(self.choices, [])
        self.assertFalse(dlg._closed)


class UrlPickerTests(_TkCase):
    ROWS = [
        ("https://www.bilibili.com/video/BV1xx?p=1", "哔哩哔哩 - Microsoft Edge", "msedge.exe"),
        ("https://chat.deepseek.com/", "DeepSeek - Microsoft Edge", "msedge.exe"),
    ]

    def make(self, rows=None, on_choose=None, on_close=None):
        self.choices = []
        rows = self.ROWS if rows is None else rows
        patches = [
            mock.patch("focusguard.picker_dialog.list_browser_windows",
                       return_value=[(1, "msedge.exe", "Edge")]),
            mock.patch("focusguard.picker_dialog.read_browser_page_urls",
                       return_value=list(rows)),
            mock.patch("focusguard.picker_dialog.winapi.get_root_window", return_value=0),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        dlg = UrlPickerDialog(
            self.root, None,
            on_choose=on_choose or self.choices.append,
            on_close=on_close or (lambda: None),
        )
        self.pump_until(lambda: dlg.listbox.size() > 0 or "没有读到" in dlg.status_label.cget("text"))
        return dlg

    def test_loads_rows_off_thread_and_site_rule_is_default(self):
        dlg = self.make()
        self.assertEqual(dlg.listbox.size(), 2)
        self.assertTrue(dlg.site_var.get())
        self.assertIn("读到 2 个页面", dlg.status_label.cget("text"))
        dlg.listbox.selection_set(0)
        dlg.confirm()
        self.assertEqual(self.choices, [["bilibili.com"]])

    def test_unchecking_site_only_keeps_exact_page(self):
        dlg = self.make()
        dlg.site_var.set(False)
        dlg.listbox.selection_set(0)
        dlg.listbox.selection_set(1)
        dlg.confirm()
        self.assertEqual(
            self.choices,
            [["https://www.bilibili.com/video/BV1xx?p=1", "https://chat.deepseek.com/"]],
        )

    def test_no_browser_rows_shows_helpful_status(self):
        dlg = self.make(rows=[])
        self.assertEqual(dlg.listbox.size(), 0)
        self.assertIn("没有读到浏览器地址", dlg.status_label.cget("text"))
        dlg.confirm()
        self.assertEqual(self.choices, [])
        self.assertFalse(dlg._closed)


class SettingsPickIntegrationTests(_TkCase):
    def make_settings(self, cfg=None):
        self.saved = []
        with mock.patch("focusguard.daily_dialog.winapi.get_root_window", return_value=0):
            dlg = DailySettingsDialog(
                self.root, cfg or DailyConfig(),
                on_save=self.saved.append, on_close=lambda: None,
            )
        return dlg

    def test_program_picker_adds_deduped_names_and_reports(self):
        dlg = self.make_settings(DailyConfig(program_blacklist=["douyin.exe"]))
        dlg._on_picked_programs(dlg.prog_black_text, ["douyin.exe", "bilibili.exe", "douyin.exe"])
        lines = dlg.prog_black_text.get("1.0", "end").split()
        self.assertEqual(lines, ["douyin.exe", "bilibili.exe"])
        self.assertIn("已加入 1 个程序", dlg.error_label.cget("text"))
        self.assertIn("bilibili.exe", dlg.error_label.cget("text"))
        # Adding the same again adds nothing and says so.
        dlg._on_picked_programs(dlg.prog_black_text, ["BILIBILI.EXE"])
        self.assertIn("已经在名单里", dlg.error_label.cget("text"))
        dlg._submit()
        self.assertEqual(self.saved[0].program_blacklist, ["douyin.exe", "bilibili.exe"])

    def test_url_picker_and_clipboard_paste_into_whitelist(self):
        dlg = self.make_settings()
        dlg._on_picked_urls(dlg.url_text, ["bilibili.com", "chat.deepseek.com"])
        self.assertIn("已加入 2 个网址", dlg.error_label.cget("text"))
        with mock.patch.object(self.root, "clipboard_get",
                               return_value="看这个（https://example.com/study），还有 bilibili.com"):
            dlg._paste_urls(dlg.url_text)
        lines = dlg.url_text.get("1.0", "end").split()
        self.assertEqual(
            lines,
            ["bilibili.com", "chat.deepseek.com", "https://example.com/study"],
        )
        self.assertIn("已加入 1 个网址", dlg.error_label.cget("text"))

    def test_paste_without_url_reports_error_and_keeps_text(self):
        dlg = self.make_settings()
        with mock.patch.object(self.root, "clipboard_get", return_value="没有链接 1.2"):
            dlg._paste_urls(dlg.url_text)
        self.assertEqual(dlg.url_text.get("1.0", "end").strip(), "")
        self.assertIn("没有找到网址", dlg.error_label.cget("text"))

    def test_picker_choice_flows_into_saved_config(self):
        dlg = self.make_settings()
        apps = [("weixin.exe", "微信"), ("msedge.exe", "Edge")]
        with mock.patch("focusguard.picker_dialog.winapi.get_root_window", return_value=0), \
                mock.patch("focusguard.daily_dialog.list_running_apps", return_value=apps), \
                mock.patch("focusguard.daily_dialog.UrlPickerDialog") as url_cls:
            dlg._pick_apps(dlg.prog_black_text)
            picker = dlg._picker
            self.assertIsInstance(picker, AppPickerDialog)
            picker.listbox.selection_set(0)
            picker.confirm()
            self.assertIsNone(dlg._picker)
            dlg._pick_urls(dlg.url_black_text)
            url_cls.assert_called_once()
            on_choose = url_cls.call_args.kwargs["on_choose"]
            on_choose(["bilibili.com"])
        self.assertEqual(dlg.prog_black_text.get("1.0", "end").strip(), "weixin.exe")
        self.assertEqual(dlg.url_black_text.get("1.0", "end").strip(), "bilibili.com")
        dlg.block_scope_var.set("blacklist")
        dlg._submit()
        saved = self.saved[0]
        self.assertEqual(saved.program_blacklist, ["weixin.exe"])
        self.assertEqual(saved.url_blacklist, ["https://bilibili.com/"])
        self.assertEqual(saved.block_scope, "blacklist")

    def test_second_picker_request_is_ignored_while_one_is_open(self):
        dlg = self.make_settings()
        fake = SimpleNamespace(win=object(), _closed=False)
        fake.win = mock.MagicMock()
        dlg._picker = fake
        with mock.patch("focusguard.daily_dialog.AppPickerDialog") as app_cls:
            dlg._pick_apps(dlg.prog_text)
            dlg._pick_urls(dlg.url_text)
            app_cls.assert_not_called()
        self.assertIs(dlg._picker, fake)

    def test_closing_settings_force_closes_open_picker(self):
        dlg = self.make_settings()
        inner = mock.MagicMock()
        inner.win = mock.MagicMock()
        inner._closed = False
        dlg._picker = inner
        dlg.close()
        inner.force_close.assert_called_once()

    def test_browse_program_adds_basename(self):
        dlg = self.make_settings()
        with mock.patch("focusguard.daily_dialog.filedialog.askopenfilename",
                        return_value=r"D:\Apps\DouYin\DouYin.EXE"):
            dlg._browse_program(dlg.prog_black_text)
        self.assertEqual(dlg.prog_black_text.get("1.0", "end").strip(), "douyin.exe")
        with mock.patch("focusguard.daily_dialog.filedialog.askopenfilename", return_value=""):
            dlg._browse_program(dlg.prog_black_text)
        self.assertEqual(dlg.prog_black_text.get("1.0", "end").strip(), "douyin.exe")


if __name__ == "__main__":
    unittest.main()
