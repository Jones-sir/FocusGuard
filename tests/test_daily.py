# -*- coding: utf-8 -*-
"""Daily mode: config persistence, whitelist matching and the DailyEngine."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from focusguard.daily import (  # noqa: E402
    DailyConfig,
    DailyEngine,
    ForegroundInfo,
    is_program_whitelisted,
    is_system_exempt_process,
    is_url_whitelisted,
    program_identity,
    registrable_host,
    url_host,
    url_site_key,
)


class ConfigTests(unittest.TestCase):
    def test_normalize_and_roundtrip(self):
        cfg = DailyConfig(
            enabled=True,
            program_whitelist=["Notepad.EXE", "notepad.exe", "  ", "C:/Apps/Code.exe"],
            url_whitelist=["chat.deepseek.com", "https://chat.deepseek.com/", "bad url://", "example.com/study/"],
            timer_minutes=999,
            anim_mode="weird",
            anim_speed="turbo",
        ).normalized()
        self.assertEqual(cfg.program_whitelist, ["notepad.exe", "c:\\apps\\code.exe"])
        self.assertEqual(cfg.url_whitelist, ["https://chat.deepseek.com/", "https://example.com/study"])
        self.assertEqual(cfg.timer_minutes, 240)
        self.assertEqual(cfg.anim_mode, "full")
        self.assertEqual(cfg.anim_speed, "normal")
        self.assertEqual(cfg.grace_seconds, 3)

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "daily_config.json"
            cfg.save(path)
            loaded = DailyConfig.load(path)
            self.assertEqual(loaded.to_dict(), cfg.to_dict())
            self.assertTrue(loaded.enabled)

    def test_load_missing_or_corrupt(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "missing.json"
            self.assertEqual(DailyConfig.load(p).to_dict(), DailyConfig().normalized().to_dict())
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(DailyConfig.load(p).enabled, False)

    def test_blacklist_fields_roundtrip_and_legacy_defaults(self):
        cfg = DailyConfig(
            enabled=True,
            block_scope="blacklist",
            program_whitelist=["notepad.exe"],
            url_whitelist=["chat.deepseek.com"],
            program_blacklist=["Douyin.EXE", "douyin.exe", "  "],
            url_blacklist=["bilibili.com", "https://example.com/shorts/"],
        ).normalized()
        self.assertEqual(cfg.block_scope, "blacklist")
        self.assertEqual(cfg.program_blacklist, ["douyin.exe"])
        self.assertEqual(cfg.url_blacklist, ["https://bilibili.com/", "https://example.com/shorts"])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "daily_config.json"
            cfg.save(path)
            loaded = DailyConfig.load(path)
            self.assertEqual(loaded.to_dict(), cfg.to_dict())
        # Old daily_config.json files (v1.2.0) load as scope "all", no blacklists.
        legacy = DailyConfig.from_dict({
            "enabled": True, "program_whitelist": ["notepad.exe"],
            "url_whitelist": [], "timer_minutes": 20,
            "anim_mode": "full", "anim_speed": "slow",
        })
        self.assertEqual(legacy.block_scope, "all")
        self.assertEqual(legacy.program_blacklist, [])
        self.assertEqual(legacy.url_blacklist, [])
        # Configs written before the grace setting existed default to 3 s.
        self.assertEqual(legacy.grace_seconds, 3)
        # Unknown scope falls back to "all".
        self.assertEqual(DailyConfig(block_scope="nope").normalized().block_scope, "all")


class WhitelistTests(unittest.TestCase):
    def test_program_matching(self):
        wl = ["notepad.exe", "code", "C:\\Apps\\Tool.exe"]
        self.assertTrue(is_program_whitelisted("notepad.exe", "C:\\Windows\\notepad.exe", wl))
        self.assertTrue(is_program_whitelisted("code.exe", "C:\\Program Files\\Code.exe", wl))
        self.assertTrue(is_program_whitelisted("tool.exe", "c:/apps/tool.exe", wl))
        self.assertFalse(is_program_whitelisted("tool.exe", "d:\\apps\\tool.exe", wl))
        self.assertFalse(is_program_whitelisted("chrome.exe", "C:\\chrome.exe", wl))
        self.assertFalse(is_program_whitelisted("", "", wl))

    def test_url_matching_host_rule_and_exact_rule(self):
        wl = ["chat.deepseek.com", "example.com/study"]
        # Host rule covers the host and subdomains.
        self.assertTrue(is_url_whitelisted("https://chat.deepseek.com/a/chat/s/abc", wl))
        self.assertTrue(is_url_whitelisted("https://chat.deepseek.com/", wl))
        self.assertTrue(is_url_whitelisted("https://sub.chat.deepseek.com/x", wl))
        self.assertFalse(is_url_whitelisted("https://notdeepseek.com/", wl))
        self.assertFalse(is_url_whitelisted("https://evilchat.deepseek.com.evil.com/", wl))
        # Exact-path rule only matches that page (fragment/trailing slash tolerated).
        self.assertTrue(is_url_whitelisted("https://example.com/study", wl))
        self.assertTrue(is_url_whitelisted("https://example.com/study/#part", wl))
        self.assertTrue(is_url_whitelisted("example.com/study", wl))
        self.assertFalse(is_url_whitelisted("https://example.com/study/other", wl))
        self.assertFalse(is_url_whitelisted("https://example.com/other", wl))
        self.assertFalse(is_url_whitelisted("about:blank", wl))

    def test_url_host_and_internal_pages(self):
        self.assertEqual(url_host("https://www.bilibili.com/video/BV1?x=1"), "www.bilibili.com")
        self.assertEqual(url_host("chat.deepseek.com/a/chat/s/x"), "chat.deepseek.com")
        self.assertEqual(url_host("about:blank"), "")
        self.assertEqual(url_host("edge://newtab"), "")
        self.assertEqual(url_host(""), "")

    def test_system_exempt(self):
        self.assertTrue(is_system_exempt_process("SearchHost.exe"))
        self.assertFalse(is_system_exempt_process("notepad.exe"))

    def test_site_key_groups_subdomains_and_uses_rules(self):
        # No rule: registrable domain groups subdomains into one site.
        self.assertEqual(url_site_key("https://www.bilibili.com/video/1"), "bilibili.com")
        self.assertEqual(url_site_key("https://t.bilibili.com/123"), "bilibili.com")
        # A host-only rule defines the site, even if shorter/longer.
        self.assertEqual(
            url_site_key("https://live.bilibili.com/1", blacklist=["bilibili.com"]),
            "bilibili.com",
        )
        # The most specific matching blacklist rule wins.
        self.assertEqual(
            url_site_key(
                "https://live.bilibili.com/1",
                blacklist=["bilibili.com", "live.bilibili.com"],
            ),
            "live.bilibili.com",
        )
        # Whitelist rules never split a blacklisted site (blacklist wins).
        self.assertEqual(
            url_site_key(
                "https://www.bilibili.com/video/1",
                blacklist=["bilibili.com"],
            ),
            "bilibili.com",
        )
        # A path rule is not a site rule.
        self.assertEqual(
            url_site_key(
                "https://www.bilibili.com/video",
                blacklist=["https://www.bilibili.com/video"],
            ),
            "bilibili.com",
        )
        # Multi-label public suffixes and shared hosting.
        self.assertEqual(registrable_host("www.example.com.cn"), "example.com.cn")
        self.assertEqual(registrable_host("alice.github.io"), "alice.github.io")
        self.assertNotEqual(
            url_site_key("https://alice.github.io/"), url_site_key("https://bob.github.io/")
        )
        self.assertEqual(registrable_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(registrable_host("localhost"), "localhost")
        self.assertEqual(url_site_key(""), "")
        self.assertEqual(url_site_key("edge://newtab"), "")

    def test_program_identity_groups_windows_of_same_executable(self):
        self.assertEqual(
            program_identity("Weixin.exe", r"C:\Program Files\Tencent\Weixin\Weixin.exe"),
            r"c:\program files\tencent\weixin\weixin.exe",
        )
        # Missing path falls back to the process name; slashes/case normalized.
        self.assertEqual(program_identity("Notepad.EXE", ""), "notepad.exe")
        self.assertEqual(program_identity("x.exe", "C:/Apps/X.exe"), r"c:\apps\x.exe")
        self.assertEqual(program_identity("", ""), "")


class DailyEngineTests(unittest.TestCase):
    def make(self, **kw):
        opts = {"enabled": True, "timer_minutes": 20, "grace_seconds": 0}
        opts.update(kw)
        cfg = DailyConfig(**opts).normalized()
        return DailyEngine(cfg)

    @staticmethod
    def app(hwnd=100, proc="notepad.exe", path="C:\\Windows\\notepad.exe", root=None, title="Untitled"):
        return ForegroundInfo(
            hwnd=hwnd, root_hwnd=root or hwnd, proc_name=proc, proc_path=path, title=title,
        )

    @staticmethod
    def web(hwnd=200, url="https://www.bilibili.com/video/1", proc="msedge.exe"):
        return ForegroundInfo(
            hwnd=hwnd, root_hwnd=hwnd, proc_name=proc, proc_path="C:\\msedge.exe",
            title="bilibili", is_browser=True, url=url,
        )

    def test_entry_quiz_then_admission_and_timer(self):
        engine = self.make(timer_minutes=1)
        info = self.app()
        d = engine.tick(info, 0.0, 0.3)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "notepad")
        # While pending, ticks are skipped (no duplicate queue spam).
        self.assertEqual(engine.tick(info, 0.5, 0.3).action, "skip")
        p = engine.approve_pending()
        self.assertEqual(p["key"], ("app", r"c:\windows\notepad.exe"))
        self.assertIsNone(engine.approve_pending())
        # Admitted: allowed, accumulates foreground time.
        self.assertEqual(engine.tick(info, 1.0, 30.0).action, "allow")
        # dt is clamped to 2s so a stalled tick cannot fast-forward the timer.
        self.assertEqual(engine.tick(info, 2.0, 1000.0).action, "allow")
        # Keep accumulating to 60s.
        d = None
        for i in range(45):
            d = engine.tick(info, 3.0 + i, 1.4)
            if d.action == "quiz_timer":
                break
        self.assertEqual(d.action, "quiz_timer")
        self.assertEqual(d.payload["minutes"], 1)
        self.assertEqual(d.payload["hwnd"], 100)
        # Resolving timer revokes admission -> next tick asks for entry again.
        self.assertEqual(engine.tick(info, 100.0, 1.0).action, "skip")
        resolved = engine.resolve_timer_pending()
        self.assertEqual(resolved["key"], ("app", r"c:\windows\notepad.exe"))
        self.assertEqual(engine.tick(info, 101.0, 1.0).action, "quiz_entry")

    def test_timer_zero_disables_reminder(self):
        engine = self.make(timer_minutes=0)
        info = self.app()
        engine.tick(info, 0.0, 0.3)
        engine.approve_pending()
        for i in range(200):
            self.assertEqual(engine.tick(info, i, 2.0).action, "allow")

    def test_whitelisted_program_never_quizzed_or_timed(self):
        engine = self.make(program_whitelist=["notepad.exe"], timer_minutes=1)
        info = self.app()
        for i in range(100):
            self.assertEqual(engine.tick(info, i, 2.0).action, "allow")
        self.assertEqual(engine.admissions, {})

    def test_exempt_and_missing_info_allowed(self):
        engine = self.make()
        self.assertEqual(engine.tick(None, 0, 1).action, "allow")
        self.assertEqual(engine.tick(ForegroundInfo(hwnd=1, exempt=True), 0, 1).action, "allow")
        self.assertEqual(engine.tick(self.app(proc="SearchHost.exe"), 0, 1).action, "allow")

    def test_browser_url_whitelist_and_host_navigation(self):
        engine = self.make(url_whitelist=["chat.deepseek.com"], timer_minutes=10)
        # Whitelisted site: allowed, no quiz, no admission.
        self.assertEqual(engine.tick(self.web(url="https://chat.deepseek.com/a/chat/s/x"), 0, 1).action, "allow")
        # Internal browser page: neutral.
        self.assertEqual(engine.tick(self.web(url="edge://newtab"), 0, 1).action, "allow")
        self.assertEqual(engine.tick(self.web(url="about:blank"), 0, 1).action, "allow")
        # Unlisted site: entry quiz keyed by window + site (registrable domain).
        d = engine.tick(self.web(), 1, 1)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "bilibili.com")
        self.assertEqual(d.payload["key"], ("web", 200, "bilibili.com"))
        engine.approve_pending()
        self.assertEqual(engine.tick(self.web(url="https://www.bilibili.com/video/2"), 2, 1).action, "allow")
        # Moving to another path on the same site stays admitted.
        self.assertEqual(engine.tick(self.web(url="https://www.bilibili.com/"), 3, 1).action, "allow")
        # Moving to another subdomain of the same site stays admitted too.
        self.assertEqual(engine.tick(self.web(url="https://search.bilibili.com/all?keyword=x"), 4, 1).action, "allow")
        self.assertEqual(engine.tick(self.web(url="https://t.bilibili.com/123"), 5, 1).action, "allow")
        # Jumping to another site revokes the old admission and asks for the new one.
        d = engine.tick(self.web(url="https://www.douyin.com/"), 6, 1)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "douyin.com")
        engine.approve_pending()
        # Coming back to bilibili asks again.
        d = engine.tick(self.web(), 7, 1)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "bilibili.com")

    def test_all_windows_of_same_program_share_admission(self):
        engine = self.make()
        main_win = self.app(hwnd=100)
        engine.tick(main_win, 0, 1)
        engine.approve_pending()
        # A modal dialog owned by the same app shares the admission.
        dialog = self.app(hwnd=101, root=100, title="另存为")
        self.assertEqual(engine.tick(dialog, 1, 1).action, "allow")
        # A separate top-level window of the same executable shares it too.
        self.assertEqual(engine.tick(self.app(hwnd=102), 2, 1).action, "allow")
        # Another program still needs its own entry quiz.
        other = self.app(hwnd=103, proc="calc.exe", path=r"C:\Windows\calc.exe")
        self.assertEqual(engine.tick(other, 3, 1).action, "quiz_entry")

    def test_wechat_image_viewer_shares_main_window_admission_and_timer(self):
        # Blacklist-only scope, WeChat blacklisted (the user's setup).
        engine = self.make(block_scope="blacklist", program_blacklist=["weixin.exe"], timer_minutes=1)
        wx_path = r"C:\Program Files\Tencent\Weixin\Weixin.exe"
        main = self.app(hwnd=100, proc="weixin.exe", path=wx_path, title="Weixin")
        d = engine.tick(main, 0.0, 1.0)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "weixin")
        self.assertEqual(d.payload["key"], ("app", r"c:\program files\tencent\weixin\weixin.exe"))
        engine.approve_pending()
        # Clicking an image opens a separate top-level window ("Photos and
        # Videos") in the same program: no second quiz.
        viewer = self.app(hwnd=101, proc="weixin.exe", path=wx_path, title="Photos and Videos")
        self.assertEqual(engine.tick(viewer, 0.5, 0.5).action, "allow")
        # Another Weixin.exe process/window of the same executable also shares.
        chat = self.app(hwnd=102, proc="weixin.exe", path=wx_path, title="群聊")
        self.assertEqual(engine.tick(chat, 1.0, 0.5).action, "allow")
        self.assertEqual(list(engine.admissions), [("app", r"c:\program files\tencent\weixin\weixin.exe")])
        # Usage time accumulates across all Weixin windows into one timer.
        d = None
        for i in range(40):
            info = viewer if i % 2 else main
            d = engine.tick(info, 2.0 + i, 1.8)
            if d.action == "quiz_timer":
                break
        self.assertEqual(d.action, "quiz_timer")
        self.assertEqual(d.payload["label"], "weixin")
        self.assertIn(d.payload["root_hwnd"], (100, 101))
        self.assertEqual(d.payload["minutes"], 1)

    def test_program_admission_lasts_until_all_windows_closed(self):
        alive = {100, 101}
        cfg = DailyConfig(
            enabled=True, block_scope="blacklist",
            program_blacklist=["weixin.exe"], timer_minutes=20, grace_seconds=0,
        ).normalized()
        engine = DailyEngine(cfg, is_window_fn=lambda h: h in alive)
        wx_path = r"C:\Program Files\Tencent\Weixin\Weixin.exe"
        main = self.app(hwnd=100, proc="weixin.exe", path=wx_path, title="Weixin")
        viewer = self.app(hwnd=101, proc="weixin.exe", path=wx_path, title="Photos and Videos")
        engine.tick(main, 0.0, 1.0)
        engine.approve_pending()
        self.assertEqual(engine.tick(viewer, 1.0, 1.0).action, "allow")
        # Closing the image viewer keeps the admission: main window still open.
        alive.discard(101)
        self.assertEqual(engine.tick(main, 2.0, 1.0).action, "allow")
        self.assertEqual(len(engine.admissions), 1)
        # Closing the last window ends the admission -> reopening asks again.
        alive.discard(100)
        engine.tick(ForegroundInfo(hwnd=7, exempt=True), 3.0, 0.3)
        self.assertEqual(engine.admissions, {})
        d = engine.tick(main, 4.0, 1.0)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "weixin")

    def test_closed_window_admission_pruned(self):
        alive = {100}
        engine = DailyEngine(
            DailyConfig(enabled=True, timer_minutes=10),
            is_window_fn=lambda h: h in alive,
        )
        info = self.app(hwnd=100)
        engine.tick(info, 0, 1)
        engine.approve_pending()
        self.assertEqual(engine.tick(info, 1, 1).action, "allow")
        alive.discard(100)
        self.assertEqual(engine.tick(info, 2, 1).action, "quiz_entry")

    def test_update_config_clears_state(self):
        engine = self.make()
        info = self.app()
        engine.tick(info, 0, 1)
        engine.approve_pending()
        self.assertEqual(len(engine.admissions), 1)
        # Editing whitelist re-evaluates everything.
        engine.update_config(DailyConfig(enabled=True, program_whitelist=["x.exe"], timer_minutes=20))
        self.assertEqual(engine.admissions, {})
        # Disabling clears everything and ticks skip.
        engine.tick(info, 1, 1)
        engine.update_config(DailyConfig(enabled=False))
        self.assertEqual(engine.admissions, {})
        self.assertEqual(engine.tick(info, 2, 1).action, "skip")
        self.assertEqual(engine.tick(info, 3, 1).action, "skip")

    def test_cancel_pending_allows_retry(self):
        engine = self.make()
        info = self.app()
        self.assertEqual(engine.tick(info, 0, 1).action, "quiz_entry")
        engine.cancel_pending()
        self.assertEqual(engine.tick(info, 1, 1).action, "quiz_entry")

    # -- blacklist / block scope -------------------------------------------
    def test_blacklist_scope_only_quizzes_listed_apps(self):
        engine = self.make(
            block_scope="blacklist",
            program_blacklist=["douyin.exe", "weixin.exe"],
            timer_minutes=1,
        )
        # Unlisted app: allowed forever, never admitted, never timed.
        other = self.app(hwnd=150, proc="notepad.exe")
        for i in range(100):
            self.assertEqual(engine.tick(other, i, 2.0).action, "allow")
        self.assertEqual(engine.admissions, {})
        # Blacklisted app: entry quiz, then usage timer.
        busy = self.app(hwnd=300, proc="douyin.exe", path="C:\\Apps\\douyin.exe")
        d = engine.tick(busy, 1, 1)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "douyin")
        self.assertEqual(d.payload["key"], ("app", r"c:\apps\douyin.exe"))
        engine.approve_pending()
        d = None
        for i in range(40):
            d = engine.tick(busy, 2 + i, 1.8)
            if d.action == "quiz_timer":
                break
        self.assertEqual(d.action, "quiz_timer")
        self.assertEqual(d.payload["minutes"], 1)

    def test_blacklist_scope_urls_and_priority(self):
        engine = self.make(
            block_scope="blacklist",
            url_blacklist=["bilibili.com"],
            url_whitelist=["www.bilibili.com", "chat.deepseek.com"],
        )
        # Unlisted site in blacklist-only scope: no quiz.
        self.assertEqual(engine.tick(self.web(url="https://example.com/"), 0, 1).action, "allow")
        # Site blacklist beats a whitelist entry for the same host.
        d = engine.tick(self.web(url="https://www.bilibili.com/video/1"), 1, 1)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "bilibili.com")
        self.assertEqual(d.payload["key"], ("web", 200, "bilibili.com"))
        engine.cancel_pending()
        # Whitelisted site stays exempt.
        self.assertEqual(
            engine.tick(self.web(url="https://chat.deepseek.com/a/chat/s/x"), 2, 1).action,
            "allow",
        )

    def test_blacklist_site_rule_covers_all_subdomains_with_one_admission(self):
        engine = self.make(
            block_scope="blacklist",
            url_blacklist=["bilibili.com"],
            timer_minutes=1,
        )
        d = engine.tick(self.web(url="https://www.bilibili.com/video/1"), 0.0, 1.0)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "bilibili.com")
        self.assertEqual(d.payload["key"], ("web", 200, "bilibili.com"))
        engine.approve_pending()
        # Clicking links across the site's subdomains never re-prompts.
        pages = [
            "https://search.bilibili.com/all?keyword=x",
            "https://t.bilibili.com/123",
            "https://live.bilibili.com/25014091?live_from=85001",
            "https://www.bilibili.com/video/BV1xx",
            "https://bilibili.com/",
        ]
        for i, url in enumerate(pages):
            self.assertEqual(
                engine.tick(self.web(url=url), 1.0 + i, 1.0).action, "allow",
                msg=url,
            )
        self.assertEqual(list(engine.admissions), [("web", 200, "bilibili.com")])
        # The 20-minute timer is shared by the whole site too: one reminder.
        d = None
        for i in range(40):
            d = engine.tick(self.web(url="https://t.bilibili.com/9"), 10.0 + i, 1.8)
            if d.action == "quiz_timer":
                break
        self.assertEqual(d.action, "quiz_timer")
        self.assertEqual(d.payload["label"], "bilibili.com")
        self.assertEqual(d.payload["key"], ("web", 200, "bilibili.com"))
        self.assertEqual(d.payload["minutes"], 1)
        engine.resolve_timer_pending()
        # After the reminder quiz the site is revoked: one fresh entry quiz.
        d = engine.tick(self.web(url="https://www.bilibili.com/"), 99.0, 1.0)
        self.assertEqual(d.action, "quiz_entry")

    def test_leaving_site_revokes_subdomain_admission(self):
        engine = self.make(block_scope="blacklist", url_blacklist=["bilibili.com"])
        engine.tick(self.web(url="https://www.bilibili.com/"), 0.0, 1.0)
        engine.approve_pending()
        self.assertEqual(
            engine.tick(self.web(url="https://t.bilibili.com/1"), 1.0, 1.0).action, "allow"
        )
        # Another (unlisted, allowed) site counts as leaving.
        self.assertEqual(
            engine.tick(self.web(url="https://www.baidu.com/"), 2.0, 1.0).action, "allow"
        )
        self.assertEqual(engine.admissions, {})
        d = engine.tick(self.web(url="https://live.bilibili.com/1"), 3.0, 1.0)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["label"], "bilibili.com")

    def test_exact_page_whitelist_does_not_revoke_site_admission(self):
        # Block-all scope with one whitelisted page on the same site.
        engine = self.make(url_whitelist=["example.com/study"])
        d = engine.tick(self.web(url="https://example.com/other"), 0.0, 1.0)
        self.assertEqual(d.action, "quiz_entry")
        self.assertEqual(d.payload["key"], ("web", 200, "example.com"))
        engine.approve_pending()
        self.assertEqual(engine.tick(self.web(url="https://example.com/study"), 1.0, 1.0).action, "allow")
        # Back to a blocked page of the same site: admission survived.
        self.assertEqual(engine.tick(self.web(url="https://example.com/other"), 2.0, 1.0).action, "allow")
        self.assertEqual(engine.tick(self.web(url="https://example.com/study"), 3.0, 1.0).action, "allow")
        # Leaving the site still asks.
        d = engine.tick(self.web(url="https://www.douyin.com/"), 4.0, 1.0)
        self.assertEqual(d.action, "quiz_entry")

    def test_blacklist_overrides_whitelist_in_all_scope(self):
        engine = self.make(
            program_whitelist=["notepad.exe"],
            program_blacklist=["notepad.exe"],
        )
        self.assertEqual(engine.tick(self.app(), 0, 1).action, "quiz_entry")
        # A blacklisted browser executable is quizzed even on unlisted sites,
        # while a whitelisted browser is exempt except on blacklisted URLs.
        engine2 = self.make(program_whitelist=["msedge.exe"], url_blacklist=["douyin.com"])
        self.assertEqual(engine2.tick(self.web(url="https://www.douyin.com/"), 0, 1).action, "quiz_entry")
        engine2.cancel_pending()
        self.assertEqual(engine2.tick(self.web(url="https://www.bilibili.com/"), 1, 1).action, "allow")
        engine3 = self.make(program_blacklist=["chrome.exe"])
        self.assertEqual(
            engine3.tick(self.web(proc="chrome.exe", url="https://example.com/"), 0, 1).action,
            "quiz_entry",
        )

    def test_blacklist_removed_while_admitted_asks_again(self):
        engine = self.make(block_scope="blacklist", program_blacklist=["douyin.exe"])
        info = self.app(hwnd=300, proc="douyin.exe")
        engine.tick(info, 0, 1)
        engine.approve_pending()
        self.assertEqual(engine.tick(info, 1, 1).action, "allow")
        # Config change clears admissions and re-evaluates immediately.
        engine.update_config(DailyConfig(enabled=True, block_scope="blacklist"))
        self.assertEqual(engine.admissions, {})
        self.assertEqual(engine.tick(info, 2, 1).action, "allow")


class GraceTests(unittest.TestCase):
    """Entry quiz waits for a configurable grace period (default 3 s).

    Protects brief foreground flashes such as the WeChat/QQ screenshot overlay.
    """

    def make(self, grace, **kw):
        opts = {"enabled": True, "timer_minutes": 20, "grace_seconds": grace}
        opts.update(kw)
        return DailyEngine(DailyConfig(**opts).normalized())

    @staticmethod
    def app(hwnd=100, proc="notepad.exe", path="C:\\Windows\\notepad.exe"):
        return ForegroundInfo(
            hwnd=hwnd, root_hwnd=hwnd, proc_name=proc, proc_path=path, title="t",
        )

    @staticmethod
    def web(hwnd=200, url="https://www.bilibili.com/video/1"):
        return ForegroundInfo(
            hwnd=hwnd, root_hwnd=hwnd, proc_name="msedge.exe",
            proc_path="C:\\msedge.exe", title="b", is_browser=True, url=url,
        )

    def test_grace_config_defaults_and_clamps(self):
        self.assertEqual(DailyConfig().grace_seconds, 3)
        self.assertEqual(DailyConfig.from_dict({}).grace_seconds, 3)
        self.assertEqual(DailyConfig(grace_seconds=99).normalized().grace_seconds, 30)
        self.assertEqual(DailyConfig(grace_seconds=-5).normalized().grace_seconds, 0)
        self.assertEqual(DailyConfig.from_dict({"grace_seconds": "oops"}).grace_seconds, 3)
        self.assertEqual(DailyConfig(grace_seconds="5").normalized().grace_seconds, 5)

    def test_entry_quiz_fires_only_after_grace(self):
        engine = self.make(3)
        info = self.app()
        actions = [engine.tick(info, i * 0.3, 0.3).action for i in range(10)]
        # 0.3 .. 2.7 s: still inside the grace window.
        self.assertEqual(actions[:9], ["allow"] * 9)
        # The tick that reaches 3.0 s asks for the entry quiz.
        self.assertEqual(actions[9], "quiz_entry")
        self.assertTrue(engine.has_pending())

    def test_brief_flash_never_quizzes(self):
        # e.g. WeChat/QQ screenshot overlay: foreground < 1 s, then back.
        engine = self.make(3)
        overlay = self.app(hwnd=555, proc="weixin.exe", path="C:\\WeChat\\Weixin.exe")
        main = self.app(hwnd=100, proc="notepad.exe")
        for i in range(3):
            self.assertEqual(engine.tick(overlay, i * 0.3, 0.3).action, "allow")
            self.assertEqual(engine.tick(main, i * 0.3 + 0.1, 0.1).action, "allow")
        self.assertFalse(engine.has_pending())

    def test_switching_away_resets_the_countdown(self):
        engine = self.make(3, program_whitelist=["calc.exe"])
        app = self.app()
        exempt = self.app(hwnd=777, proc="calc.exe")
        self.assertEqual(engine.tick(app, 0.0, 1.5).action, "allow")
        self.assertEqual(engine.tick(app, 0.5, 1.0).action, "allow")    # 2.5 s
        self.assertEqual(engine.tick(exempt, 1.0, 0.5).action, "allow")  # resets
        # Back to the app: only 1.0 s so far, so still no quiz.
        self.assertEqual(engine.tick(app, 1.5, 1.0).action, "allow")
        self.assertEqual(engine.tick(app, 2.0, 1.0).action, "allow")
        self.assertEqual(engine.tick(app, 2.5, 1.0).action, "quiz_entry")

    def test_switching_between_two_targets_restarts_countdown(self):
        engine = self.make(3)
        a = self.app(hwnd=100)
        b = self.app(hwnd=101, proc="calc.exe", path=r"C:\Windows\calc.exe")
        self.assertEqual(engine.tick(a, 0.0, 1.5).action, "allow")
        self.assertEqual(engine.tick(a, 0.5, 1.0).action, "allow")  # a: 2.5 s
        self.assertEqual(engine.tick(b, 1.0, 1.0).action, "allow")  # b: 1.0 s
        self.assertEqual(engine.tick(a, 1.5, 1.0).action, "allow")  # a restarts
        self.assertFalse(engine.has_pending())

    def test_browser_host_change_restarts_countdown(self):
        engine = self.make(3)
        self.assertEqual(engine.tick(self.web(), 0.0, 1.5).action, "allow")
        self.assertEqual(engine.tick(self.web(), 0.5, 1.0).action, "allow")
        other = self.web(url="https://www.douyin.com/")
        self.assertEqual(engine.tick(other, 1.0, 1.0).action, "allow")
        self.assertEqual(engine.tick(self.web(), 1.5, 1.0).action, "allow")
        self.assertFalse(engine.has_pending())

    def test_browser_subdomain_switch_does_not_restart_countdown(self):
        engine = self.make(3)
        self.assertEqual(engine.tick(self.web(), 0.0, 1.5).action, "allow")
        self.assertEqual(engine.tick(self.web(), 0.5, 1.0).action, "allow")  # 2.5 s
        # Same site, different subdomain: the countdown continues.
        sub = self.web(url="https://t.bilibili.com/123")
        self.assertEqual(engine.tick(sub, 1.0, 0.5).action, "quiz_entry")
        self.assertEqual(engine._pending["label"], "bilibili.com")

    def test_zero_grace_is_immediate(self):
        engine = self.make(0)
        self.assertEqual(engine.tick(self.app(), 0.0, 0.05).action, "quiz_entry")

    def test_dt_is_clamped_during_grace(self):
        engine = self.make(3)
        info = self.app()
        # A stalled tick must not fast-forward the grace countdown.
        self.assertEqual(engine.tick(info, 0.0, 100.0).action, "allow")
        self.assertEqual(engine.tick(info, 0.3, 1.0).action, "quiz_entry")

    def test_cancel_pending_without_leaving_app_skips_grace(self):
        engine = self.make(3)
        info = self.app()
        self.assertEqual(engine.tick(info, 0.0, 2.0).action, "allow")
        self.assertEqual(engine.tick(info, 0.3, 1.0).action, "quiz_entry")
        engine.cancel_pending()
        self.assertEqual(engine.tick(info, 0.6, 0.3).action, "quiz_entry")

    def test_changing_grace_resets_countdown(self):
        engine = self.make(3)
        info = self.app()
        self.assertEqual(engine.tick(info, 0.0, 1.5).action, "allow")
        self.assertEqual(engine.tick(info, 0.5, 1.0).action, "allow")  # 2.5 s
        engine.update_config(
            DailyConfig(enabled=True, timer_minutes=20, grace_seconds=5).normalized()
        )
        self.assertEqual(engine.tick(info, 1.0, 1.0).action, "allow")  # restarted: 1.0 s
        self.assertEqual(engine.tick(info, 1.5, 1.0).action, "allow")  # 2.0 s
        self.assertFalse(engine.has_pending())

    def test_changing_grace_keeps_admissions(self):
        engine = self.make(0)
        info = self.app()
        engine.tick(info, 0.0, 0.3)
        engine.approve_pending()
        self.assertEqual(len(engine.admissions), 1)
        engine.update_config(
            DailyConfig(enabled=True, timer_minutes=20, grace_seconds=10).normalized()
        )
        self.assertEqual(len(engine.admissions), 1)
        self.assertEqual(engine.tick(info, 1.0, 0.3).action, "allow")

    def test_disabling_clears_countdown(self):
        engine = self.make(3)
        info = self.app()
        self.assertEqual(engine.tick(info, 0.0, 2.0).action, "allow")
        engine.update_config(DailyConfig(enabled=False))
        self.assertEqual(engine.tick(info, 0.3, 0.3).action, "skip")
        engine.update_config(DailyConfig(enabled=True, grace_seconds=3).normalized())
        self.assertEqual(engine.tick(info, 0.6, 1.0).action, "allow")  # starts over


if __name__ == "__main__":
    unittest.main(verbosity=2)
