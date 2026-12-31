# -*- coding: utf-8 -*-
"""Settings dialog for Daily Mode: whitelists, timer interval, prompt animation."""
from __future__ import annotations

import os
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog
from typing import Callable, Optional

from . import winapi
from .daily import (
    ANIM_MODES,
    ANIM_MODE_LABELS,
    ANIM_SPEEDS,
    ANIM_SPEED_LABELS,
    BLOCK_SCOPES,
    BLOCK_SCOPE_LABELS,
    DEFAULT_GRACE_SECONDS,
    DEFAULT_TIMER_MINUTES,
    ENTRY_PROMPT_TEXT,
    GRACE_PRESETS,
    MAX_GRACE_SECONDS,
    MAX_TIMER_MINUTES,
    TIMER_PRESETS,
    DailyConfig,
    clean_program_list,
    clean_url_list,
    normalize_program_entry,
)
from .focus import normalize_url
from .popup import (
    ACCENT,
    ACCENT_LIGHT,
    BG,
    BORDER,
    CARD,
    DANGER,
    DIM,
    INPUT_BG,
    MUTED,
    TEXT,
)
from .picker_dialog import (
    AppPickerDialog,
    UrlPickerDialog,
    extract_urls,
    list_running_apps,
)
from .prompt_anim import AnimatedPrompt


class DailySettingsDialog:
    BASE_W = 720

    def __init__(
        self,
        root: tk.Tk,
        config: DailyConfig,
        on_save: Callable[[DailyConfig], None],
        on_close: Callable[[], None],
    ):
        self.root = root
        self.on_save = on_save
        self.on_close = on_close
        self._closed = False
        self._scale = self._compute_scale()
        self._fonts: dict = {}
        self.win: Optional[tk.Toplevel] = None
        self._hwnd = 0
        self._preview_anim: Optional[AnimatedPrompt] = None
        self._preview_holder: Optional[tk.Frame] = None
        self._preview_job = None
        self._picker = None

        cfg = config.normalized()
        self.enabled_var = tk.BooleanVar(master=root, value=cfg.enabled)
        self.block_scope_var = tk.StringVar(master=root, value=cfg.block_scope)
        self.timer_var = tk.StringVar(master=root, value=str(cfg.timer_minutes))
        self.grace_var = tk.StringVar(master=root, value=str(cfg.grace_seconds))
        self.anim_mode_var = tk.StringVar(master=root, value=cfg.anim_mode)
        self.anim_speed_var = tk.StringVar(master=root, value=cfg.anim_speed)
        self.prog_text: Optional[tk.Text] = None
        self.url_text: Optional[tk.Text] = None
        self.prog_black_text: Optional[tk.Text] = None
        self.url_black_text: Optional[tk.Text] = None
        self.error_label: Optional[tk.Label] = None
        self._build(cfg)

    # -- helpers -----------------------------------------------------------
    def _px(self, value: float) -> int:
        return max(1, int(round(value * self._scale)))

    def _font(self, name: str, size: int, weight: str = "normal"):
        key = (name, size, weight)
        if key not in self._fonts:
            self._fonts[key] = tkfont.Font(self.root, family=name, size=size, weight=weight)
        return self._fonts[key]

    def _compute_scale(self) -> float:
        try:
            scale = float(self.root.winfo_fpixels("1i")) / 96.0
        except Exception:
            scale = 1.0
        return max(1.0, min(2.0, round(scale, 2)))

    def _make_text(self, parent, content: str, height: int = 5) -> tk.Text:
        txt = tk.Text(
            parent, height=height, wrap="none", bg=INPUT_BG, fg=TEXT,
            insertbackground=ACCENT, relief="flat", bd=0,
            highlightthickness=self._px(1), highlightbackground=BORDER,
            highlightcolor=ACCENT, font=self._font("Microsoft YaHei UI", 9),
            padx=self._px(8), pady=self._px(6), undo=True,
        )
        txt.insert("1.0", content)
        return txt

    def _pill(self, parent, text: str, var: tk.StringVar, value: str, command=None) -> tk.Radiobutton:
        btn = tk.Radiobutton(
            parent, text=text, variable=var, value=value, command=command,
            indicatoron=0, bg=CARD, fg=MUTED, selectcolor=ACCENT,
            activebackground="#1E293B", activeforeground=TEXT,
            relief="flat", bd=0, cursor="hand2", highlightthickness=0,
            font=self._font("Microsoft YaHei UI", 9), padx=self._px(11), pady=self._px(5),
        )
        return btn

    def _small_button(self, parent, text: str, command) -> tk.Button:
        return tk.Button(
            parent, text=text, command=command,
            bg=BG, fg=ACCENT_LIGHT, activebackground="#1E293B",
            activeforeground=ACCENT_LIGHT, relief="flat", bd=0, cursor="hand2",
            highlightthickness=self._px(1), highlightbackground=BORDER,
            font=self._font("Microsoft YaHei UI", 9),
            padx=self._px(9), pady=self._px(3),
        )

    # -- layout ------------------------------------------------------------
    def _build(self, cfg: DailyConfig) -> None:
        w = self._px(self.BASE_W)
        win = tk.Toplevel(self.root)
        self.win = win
        win.withdraw()
        win.title("日常模式设置 · 专注守卫")
        win.configure(bg=BG)
        win.resizable(False, False)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _e: self.close())

        tk.Frame(win, bg=ACCENT, height=self._px(5)).pack(fill="x")
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=self._px(28), pady=self._px(13))

        # Header
        head = tk.Frame(body, bg=BG)
        head.pack(fill="x")
        tk.Label(
            head, text="● 日常模式 · 设置", bg=BG, fg=ACCENT,
            font=self._font("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        tk.Label(
            head, text="DAILY GUARD", bg=BG, fg=DIM,
            font=self._font("Segoe UI", 8, "bold"),
        ).pack(side="right")
        tk.Label(
            body, text="日常生活里的入口题与定时提醒", bg=BG, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 16, "bold"), anchor="w",
        ).pack(fill="x", pady=(self._px(4), self._px(3)))
        tk.Label(
            body,
            text="按“拦截范围”决定哪些程序/网站要答题；白名单豁免，黑名单必答（黑名单优先）。",
            bg=BG, fg=MUTED, font=self._font("Microsoft YaHei UI", 9), anchor="w",
            justify="left", wraplength=w - self._px(56),
        ).pack(fill="x", pady=(0, self._px(8)))

        # Enable toggle
        en = tk.Frame(body, bg=CARD, highlightbackground="#1E293B",
                      highlightthickness=self._px(1))
        en.pack(fill="x", pady=(0, self._px(9)))
        tk.Checkbutton(
            en, text="启用日常模式（保存后立即生效）", variable=self.enabled_var,
            bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
            selectcolor=INPUT_BG, highlightthickness=0, bd=0,
            font=self._font("Microsoft YaHei UI", 10, "bold"), anchor="w",
        ).pack(fill="x", padx=self._px(14), pady=self._px(6))

        # Block scope: everything-except-whitelist vs blacklist-only
        scope_card = tk.Frame(body, bg=CARD, highlightbackground="#1E293B",
                              highlightthickness=self._px(1))
        scope_card.pack(fill="x", pady=(0, self._px(9)))
        spad = tk.Frame(scope_card, bg=CARD)
        spad.pack(fill="x", padx=self._px(12), pady=self._px(9))
        srow = tk.Frame(spad, bg=CARD)
        srow.pack(fill="x")
        tk.Label(
            srow, text="拦截范围", bg=CARD, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left", padx=(0, self._px(10)))
        for scope in BLOCK_SCOPES:
            self._pill(
                srow, BLOCK_SCOPE_LABELS[scope], self.block_scope_var, scope,
            ).pack(side="left", padx=(0, self._px(6)))
        tk.Label(
            spad,
            text="“全部拦截”：除白名单外都要答题；“只拦截黑名单”：只有黑名单里的才答题；同一项两边都有时按黑名单。",
            bg=CARD, fg=DIM, anchor="w", justify="left",
            font=self._font("Microsoft YaHei UI", 8),
            wraplength=w - self._px(84),
        ).pack(fill="x", pady=(self._px(5), 0))

        # Whitelist / blacklist grids: two columns each
        cols = tk.Frame(body, bg=BG)
        cols.pack(fill="x")
        cols.grid_columnconfigure(0, weight=1, uniform="col")
        cols.grid_columnconfigure(1, weight=1, uniform="col")
        col_w = (w - self._px(56) - self._px(14)) // 2

        def list_card(row, col, title, hint, content, actions=()):
            card = tk.Frame(cols, bg=CARD, highlightbackground="#1E293B",
                            highlightthickness=self._px(1))
            card.grid(row=row, column=col, sticky="nsew",
                      pady=(0, self._px(8)) if row == 0 else (0, 0),
                      padx=(0, self._px(14)) if col == 0 else (0, 0))
            pad = tk.Frame(card, bg=CARD)
            pad.pack(fill="both", expand=True, padx=self._px(12), pady=self._px(8))
            tk.Label(
                pad, text=title, bg=CARD, fg=TEXT,
                font=self._font("Microsoft YaHei UI", 9, "bold"), anchor="w",
            ).pack(fill="x")
            txt = self._make_text(pad, content, height=2)
            txt.pack(fill="x", pady=(self._px(4), self._px(4)))
            if actions:
                arow = tk.Frame(pad, bg=CARD)
                arow.pack(fill="x", pady=(0, self._px(5)))
                for text, command in actions:
                    self._small_button(arow, text, command).pack(
                        side="left", padx=(0, self._px(5)),
                    )
            tk.Label(
                pad, text=hint, bg=CARD, fg=DIM, justify="left", anchor="w",
                font=self._font("Microsoft YaHei UI", 8),
                wraplength=col_w - self._px(30),
            ).pack(fill="x")
            return txt

        self.prog_text = list_card(
            0, 0, "程序白名单（豁免：免入口题、不计时）",
            "按程序名匹配（如 weixin.exe）；要限定具体路径可手填完整路径。",
            "\n".join(cfg.program_whitelist),
            [
                ("选择应用…", lambda: self._pick_apps(self.prog_text)),
                ("浏览 exe…", lambda: self._browse_program(self.prog_text)),
            ],
        )
        self.url_text = list_card(
            0, 1, "网址白名单（豁免：免入口题、不计时）",
            "只写域名 = 整个网站豁免（如 chat.deepseek.com）；带路径 = 仅该页面（如 example.com/study）",
            "\n".join(cfg.url_whitelist),
            [
                ("从浏览器选择…", lambda: self._pick_urls(self.url_text)),
                ("粘贴剪贴板", lambda: self._paste_urls(self.url_text)),
            ],
        )
        self.prog_black_text = list_card(
            1, 0, "程序黑名单（拦截：入口题 + 定时提醒）",
            "按程序名匹配（如 douyin.exe）；黑名单优先于白名单。",
            "\n".join(cfg.program_blacklist),
            [
                ("选择应用…", lambda: self._pick_apps(self.prog_black_text)),
                ("浏览 exe…", lambda: self._browse_program(self.prog_black_text)),
            ],
        )
        self.url_black_text = list_card(
            1, 1, "网址黑名单（拦截：入口题 + 定时提醒）",
            "只写域名 = 整个网站拦截（含子域名，如 bilibili.com）；带路径 = 仅该页面",
            "\n".join(cfg.url_blacklist),
            [
                ("从浏览器选择…", lambda: self._pick_urls(self.url_black_text)),
                ("粘贴剪贴板", lambda: self._paste_urls(self.url_black_text)),
            ],
        )

        # Timer reminder row
        timer_card = tk.Frame(body, bg=CARD, highlightbackground="#1E293B",
                              highlightthickness=self._px(1))
        timer_card.pack(fill="x", pady=(self._px(9), self._px(9)))
        tpad = tk.Frame(timer_card, bg=CARD)
        tpad.pack(fill="x", padx=self._px(12), pady=self._px(9))
        trow = tk.Frame(tpad, bg=CARD)
        trow.pack(fill="x")
        tk.Label(
            trow, text="定时提醒：同一应用累计使用满", bg=CARD, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        timer_entry = tk.Entry(
            trow, textvariable=self.timer_var, width=4, justify="center",
            bg=INPUT_BG, fg=TEXT, insertbackground=ACCENT, relief="flat", bd=0,
            font=self._font("Segoe UI", 11, "bold"), highlightthickness=self._px(1),
            highlightbackground=BORDER, highlightcolor=ACCENT,
        )
        timer_entry.pack(side="left", padx=(self._px(8), self._px(4)), ipady=self._px(2))
        tk.Label(
            trow, text="分钟", bg=CARD, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        tk.Label(
            trow, text="快捷：", bg=CARD, fg=DIM,
            font=self._font("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(self._px(14), self._px(4)))
        for minutes in TIMER_PRESETS:
            tk.Button(
                trow, text=str(minutes), command=lambda m=minutes: self.timer_var.set(str(m)),
                bg=BG, fg=TEXT, activebackground="#1E293B", activeforeground=TEXT,
                relief="flat", bd=0, cursor="hand2", highlightthickness=self._px(1),
                highlightbackground=BORDER, font=self._font("Segoe UI", 9, "bold"),
                padx=self._px(12), pady=self._px(3),
            ).pack(side="left", padx=(0, self._px(5)))

        grow = tk.Frame(tpad, bg=CARD)
        grow.pack(fill="x", pady=(self._px(7), 0))
        tk.Label(
            grow, text="入口题延迟：切到需答题的应用后先等", bg=CARD, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        grace_entry = tk.Entry(
            grow, textvariable=self.grace_var, width=3, justify="center",
            bg=INPUT_BG, fg=TEXT, insertbackground=ACCENT, relief="flat", bd=0,
            font=self._font("Segoe UI", 11, "bold"), highlightthickness=self._px(1),
            highlightbackground=BORDER, highlightcolor=ACCENT,
        )
        grace_entry.pack(side="left", padx=(self._px(8), self._px(4)), ipady=self._px(2))
        tk.Label(
            grow, text="秒再弹题", bg=CARD, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        tk.Label(
            grow, text="预设：", bg=CARD, fg=DIM,
            font=self._font("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(self._px(14), self._px(4)))
        for seconds in GRACE_PRESETS:
            tk.Button(
                grow, text="立即" if seconds == 0 else str(seconds),
                command=lambda s=seconds: self.grace_var.set(str(s)),
                bg=BG, fg=TEXT, activebackground="#1E293B", activeforeground=TEXT,
                relief="flat", bd=0, cursor="hand2", highlightthickness=self._px(1),
                highlightbackground=BORDER, font=self._font("Segoe UI", 9, "bold"),
                padx=self._px(9), pady=self._px(3),
            ).pack(side="left", padx=(0, self._px(5)))

        tk.Label(
            tpad,
            text="到点弹出乘法题；答对后退出该应用并重新要求入口题。填 0 表示关闭定时提醒（最多 240 分钟）。",
            bg=CARD, fg=DIM, anchor="w", justify="left",
            font=self._font("Microsoft YaHei UI", 8),
        ).pack(fill="x", pady=(self._px(5), 0))
        tk.Label(
            tpad,
            text="入口题延迟默认 3 秒（0 = 立即，最多 30 秒）：给微信/QQ 截图快捷键这类短暂切到前台的操作留出时间，停留满该秒数才弹入口题。",
            bg=CARD, fg=DIM, anchor="w", justify="left",
            wraplength=w - self._px(84),
            font=self._font("Microsoft YaHei UI", 8),
        ).pack(fill="x", pady=(self._px(2), 0))

        # Animation settings + preview
        anim_card = tk.Frame(body, bg=CARD, highlightbackground="#1E293B",
                             highlightthickness=self._px(1))
        anim_card.pack(fill="x")
        apad = tk.Frame(anim_card, bg=CARD)
        apad.pack(fill="x", padx=self._px(12), pady=self._px(9))
        left = tk.Frame(apad, bg=CARD)
        left.pack(side="left", fill="both", expand=True)
        tk.Label(
            left, text="入口题的提示小字动画（“你点进来是为了做什么？”）",
            bg=CARD, fg=TEXT, font=self._font("Microsoft YaHei UI", 9, "bold"), anchor="w",
        ).pack(fill="x")
        mode_row = tk.Frame(left, bg=CARD)
        mode_row.pack(fill="x", pady=(self._px(6), self._px(4)))
        for mode in ANIM_MODES:
            self._pill(
                mode_row, ANIM_MODE_LABELS[mode], self.anim_mode_var, mode,
                command=self._refresh_preview,
            ).pack(side="left", padx=(0, self._px(5)))
        speed_row = tk.Frame(left, bg=CARD)
        speed_row.pack(fill="x")
        tk.Label(
            speed_row, text="速度", bg=CARD, fg=DIM,
            font=self._font("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(0, self._px(6)))
        for speed in ANIM_SPEEDS:
            self._pill(
                speed_row, ANIM_SPEED_LABELS[speed], self.anim_speed_var, speed,
                command=self._refresh_preview,
            ).pack(side="left", padx=(0, self._px(5)))
        tk.Button(
            speed_row, text="重播预览", command=lambda: self._refresh_preview(replay=True),
            bg=BG, fg=ACCENT_LIGHT, activebackground="#1E293B", activeforeground=ACCENT_LIGHT,
            relief="flat", bd=0, cursor="hand2", highlightthickness=self._px(1),
            highlightbackground=BORDER, font=self._font("Microsoft YaHei UI", 9),
            padx=self._px(10), pady=self._px(4),
        ).pack(side="left", padx=(self._px(6), 0))

        right = tk.Frame(apad, bg=CARD)
        right.pack(side="right", padx=(self._px(12), 0))
        tk.Label(
            right, text="预览", bg=CARD, fg=DIM,
            font=self._font("Microsoft YaHei UI", 8),
        ).pack(anchor="w")
        self._preview_holder = tk.Frame(
            right, bg=INPUT_BG, highlightbackground=BORDER,
            highlightthickness=self._px(1),
        )
        self._preview_holder.pack(pady=(self._px(3), 0))

        self.error_label = tk.Label(
            body, text="", bg=BG, fg=DANGER,
            font=self._font("Microsoft YaHei UI", 9), anchor="w", justify="left",
            wraplength=w - self._px(56),
        )
        self.error_label.pack(fill="x", pady=(self._px(5), 0))

        btns = tk.Frame(body, bg=BG)
        btns.pack(fill="x", pady=(self._px(7), 0))
        tk.Button(
            btns, text="取消", command=self.close,
            bg=BG, fg=MUTED, activebackground=CARD, activeforeground=TEXT,
            relief="flat", bd=0, cursor="hand2", highlightthickness=self._px(1),
            highlightbackground=BORDER, font=self._font("Microsoft YaHei UI", 10),
            padx=self._px(18), pady=self._px(8),
        ).pack(side="left")
        tk.Button(
            btns, text="保存并应用", command=self._submit,
            bg=ACCENT, fg="#052E16", activebackground=ACCENT_LIGHT,
            activeforeground="#052E16", relief="flat", bd=0, cursor="hand2",
            highlightthickness=0, font=self._font("Microsoft YaHei UI", 10, "bold"),
            padx=self._px(24), pady=self._px(8),
        ).pack(side="right")

        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        win.update_idletasks()
        h = win.winfo_reqheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.deiconify()
        win.update_idletasks()
        try:
            self._hwnd = winapi.get_root_window(win.winfo_id())
        except Exception:
            self._hwnd = 0
        try:
            win.grab_set()
        except tk.TclError:
            pass
        win.focus_force()
        if self._hwnd:
            win.after(70, self._bring_to_front)
        self._refresh_preview()

    def _refresh_preview(self, replay: bool = False) -> None:
        if self._closed or self._preview_holder is None:
            return
        if self._preview_job is not None:
            try:
                self.root.after_cancel(self._preview_job)
            except Exception:
                pass
            self._preview_job = None
        if self._preview_anim is not None:
            try:
                self._preview_anim.cancel()
            except Exception:
                pass
            try:
                self._preview_anim.destroy()
            except Exception:
                pass
            self._preview_anim = None
        anim = AnimatedPrompt(
            self._preview_holder, ENTRY_PROMPT_TEXT,
            mode=self.anim_mode_var.get(), speed=self.anim_speed_var.get(),
            bg=INPUT_BG, font_size=11,
        )
        anim.pack(padx=self._px(6), pady=self._px(4))
        self._preview_anim = anim
        self._preview_job = self.root.after(60, anim.play)

    def _bring_to_front(self) -> None:
        if self.win is None or self._closed:
            return
        try:
            if self._hwnd:
                winapi.force_foreground(self._hwnd)
            self.win.lift()
            self.win.focus_force()
        except tk.TclError:
            pass

    def _set_status(self, text: str, error: bool = False) -> None:
        if self.error_label is not None:
            try:
                self.error_label.configure(text=text, fg=DANGER if error else ACCENT_LIGHT)
            except tk.TclError:
                pass

    def _set_error(self, text: str) -> None:
        self._set_status(text, error=True)

    # -- click-to-pick helpers --------------------------------------------
    def _picker_open(self) -> bool:
        picker = self._picker
        if picker is None:
            return False
        try:
            if picker.win is not None and not picker._closed:
                picker.win.lift()
                picker.win.focus_force()
                return True
        except Exception:
            pass
        self._picker = None
        return False

    def _clear_picker(self) -> None:
        self._picker = None

    def _pick_apps(self, txt: Optional[tk.Text]) -> None:
        if self._closed or txt is None or self._picker_open():
            return
        try:
            apps = list_running_apps()
        except Exception:
            apps = []
        self._picker = AppPickerDialog(
            self.root, self.win, apps,
            on_choose=lambda procs: self._on_picked_programs(txt, procs),
            on_close=self._clear_picker,
        )

    def _browse_program(self, txt: Optional[tk.Text]) -> None:
        if self._closed or txt is None or self._picker_open() or self.win is None:
            return
        try:
            path = filedialog.askopenfilename(
                parent=self.win,
                title="选择程序",
                filetypes=[("应用程序", "*.exe"), ("所有文件", "*.*")],
            )
        except Exception:
            path = ""
        if not path:
            return
        name = os.path.basename(str(path)).strip().lower()
        if name:
            self._on_picked_programs(txt, [name])

    def _pick_urls(self, txt: Optional[tk.Text]) -> None:
        if self._closed or txt is None or self._picker_open():
            return
        self._picker = UrlPickerDialog(
            self.root, self.win,
            on_choose=lambda urls: self._on_picked_urls(txt, urls),
            on_close=self._clear_picker,
        )

    def _paste_urls(self, txt: Optional[tk.Text]) -> None:
        if self._closed or txt is None:
            return
        try:
            raw = self.root.clipboard_get()
        except Exception:
            raw = ""
        urls = extract_urls(str(raw or ""))
        if not urls:
            self._set_error("剪贴板里没有找到网址。先在浏览器地址栏复制链接，再点“粘贴剪贴板”。")
            return
        self._on_picked_urls(txt, urls)

    def _on_picked_programs(self, txt: tk.Text, values) -> None:
        if self._closed:
            return
        added = self._add_entries(txt, values, normalize_program_entry)
        self._report_added("程序", added, values)

    def _on_picked_urls(self, txt: tk.Text, values) -> None:
        if self._closed:
            return
        added = self._add_entries(txt, values, normalize_url)
        self._report_added("网址", added, values)

    def _report_added(self, kind: str, added: int, values) -> None:
        if added:
            shown = [str(v).strip() for v in values if str(v).strip()][:2]
            more = f" 等 {added} 项" if added > 2 else ""
            self._set_status(
                f"已加入 {added} 个{kind}：{'、'.join(shown)}{more}。记得点“保存并应用”。"
            )
        else:
            self._set_status(f"这些{kind}已经在名单里了，没有重复添加。")

    def _add_entries(self, txt: tk.Text, values, normalize) -> int:
        """Append entries that are not already present; return how many were added."""
        try:
            existing = {
                normalize(line)
                for line in txt.get("1.0", "end").splitlines()
                if line.strip()
            }
        except tk.TclError:
            return 0
        fresh = []
        for value in values:
            text = str(value).strip()
            key = normalize(text)
            if not text or not key or key in existing:
                continue
            existing.add(key)
            fresh.append(text)
        if not fresh:
            return 0
        try:
            current = txt.get("1.0", "end")
            if current.strip():
                txt.insert("end", "\n" + "\n".join(fresh))
            else:
                txt.delete("1.0", "end")
                txt.insert("1.0", "\n".join(fresh))
        except tk.TclError:
            return 0
        return len(fresh)

    def _submit(self) -> None:
        if self._closed:
            return
        raw_timer = self.timer_var.get().strip()
        if not raw_timer.isdigit():
            self._set_error("定时提醒请输入 0–240 的整数分钟（0 表示关闭定时提醒）。")
            return
        minutes = int(raw_timer)
        if minutes > MAX_TIMER_MINUTES:
            self._set_error(f"定时提醒最多 {MAX_TIMER_MINUTES} 分钟；建议 10、20 或 30 分钟。")
            return
        raw_grace = self.grace_var.get().strip()
        if not raw_grace.isdigit():
            self._set_error("入口题延迟请输入 0–30 的整数秒（0 表示立即弹题，默认 3 秒）。")
            return
        grace = int(raw_grace)
        if grace > MAX_GRACE_SECONDS:
            self._set_error(f"入口题延迟最多 {MAX_GRACE_SECONDS} 秒；默认 3 秒。")
            return
        prog_raw = self.prog_text.get("1.0", "end").splitlines() if self.prog_text else []
        url_raw = self.url_text.get("1.0", "end").splitlines() if self.url_text else []
        prog_black_raw = (
            self.prog_black_text.get("1.0", "end").splitlines()
            if self.prog_black_text else []
        )
        url_black_raw = (
            self.url_black_text.get("1.0", "end").splitlines()
            if self.url_black_text else []
        )
        url_lines = [line.strip() for line in url_raw if line.strip()]
        url_black_lines = [line.strip() for line in url_black_raw if line.strip()]
        bad = [line for line in url_lines + url_black_lines if not normalize_url(line)]
        if bad:
            self._set_error(
                f"网址格式无效：{bad[0]}  （示例：chat.deepseek.com 或 https://example.com/study）"
            )
            return
        scope = self.block_scope_var.get()
        if scope not in BLOCK_SCOPES:
            scope = "all"
        cfg = DailyConfig(
            enabled=bool(self.enabled_var.get()),
            block_scope=scope,
            program_whitelist=clean_program_list(prog_raw),
            url_whitelist=clean_url_list(url_lines),
            program_blacklist=clean_program_list(prog_black_raw),
            url_blacklist=clean_url_list(url_black_lines),
            timer_minutes=minutes,
            grace_seconds=grace,
            anim_mode=self.anim_mode_var.get(),
            anim_speed=self.anim_speed_var.get(),
        ).normalized()
        self._set_error("")
        callback = self.on_save
        self._close_internal(call_close_cb=False)
        try:
            callback(cfg)
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._close_internal(call_close_cb=True)

    def _close_internal(self, call_close_cb: bool) -> None:
        if self._closed:
            return
        self._closed = True
        picker = self._picker
        self._picker = None
        if picker is not None:
            try:
                picker.force_close()
            except Exception:
                pass
        if self._preview_job is not None:
            try:
                self.root.after_cancel(self._preview_job)
            except Exception:
                pass
            self._preview_job = None
        if self._preview_anim is not None:
            try:
                self._preview_anim.cancel()
            except Exception:
                pass
            self._preview_anim = None
        win = self.win
        self.win = None
        if win is not None:
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass
        if call_close_cb:
            try:
                self.on_close()
            except Exception:
                pass
