# -*- coding: utf-8 -*-
"""Daily mode: entry quizzes for apps/sites plus timed usage reminders.

Design
------
* Two ways to pick what gets quizzed, chosen by ``block_scope``:
  - ``"all"`` (default): everything opened requires an entry quiz unless the
    program or URL is on the whitelist;
  - ``"blacklist"``: only programs/URLs on the blacklist are quizzed.
  A blacklist entry always wins over a whitelist entry, and only quizzed
  targets accumulate timer usage.
* An *admission* is granted after the entry quiz is solved, per program
  (ordinary apps) or per window + website (browsers).  A program is identified
  by its executable path, so every window of that program shares one admission
  — e.g. WeChat's main window and its "Photos and Videos" image viewer, or
  several windows/processes of the same executable.  The admission lasts until
  all of that program's windows have been closed, then reopening it asks again.
  A website is the host rule that covers the page (``bilibili.com`` covers
  ``www.``, ``search.``, ``t.``, ``live.bilibili.com`` ... as one site),
  otherwise the registrable domain.  Navigating a browser to another site asks
  again; browsing around inside the same site does not.
* The entry quiz only appears after the target has stayed in the foreground
  for ``grace_seconds`` (default 3, 0 = immediately).  Brief foreground flashes
  — most notably the WeChat / QQ screenshot overlay — therefore do not trigger
  a quiz; switching away resets the countdown.
* While an admission is active and in the foreground, foreground time adds up.
  When it reaches ``timer_minutes``, a timed reminder quiz is raised; solving
  it revokes the admission and asks the app layer to close/minimize the window.
* Whitelisted programs and whitelisted URLs are always allowed and never
  accumulate timer usage.
* Focus mode pauses daily mode at the app layer.

The ``DailyEngine`` here is a pure state machine (no Win32 calls); the app
feeds it foreground observations and reacts to its decisions.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from .focus import normalize_url, urls_match

DEFAULT_TIMER_MINUTES = 20
MAX_TIMER_MINUTES = 240
TIMER_PRESETS = (10, 20, 30)
DEFAULT_GRACE_SECONDS = 3
MAX_GRACE_SECONDS = 30
GRACE_PRESETS = (0, 1, 3, 5, 10)
ENTRY_PROMPT_TEXT = "你点进来是为了做什么？"

ANIM_MODES = ("full", "pop", "sweep", "off")
ANIM_SPEEDS = ("slow", "normal", "fast")
ANIM_MODE_LABELS = {
    "full": "逐字弹出 + 高光扫过",
    "pop": "仅逐字弹出",
    "sweep": "仅高光扫过",
    "off": "关闭动画",
}
ANIM_SPEED_LABELS = {"slow": "慢", "normal": "适中", "fast": "快"}

BLOCK_SCOPES = ("all", "blacklist")
BLOCK_SCOPE_LABELS = {
    "all": "全部拦截（白名单豁免）",
    "blacklist": "只拦截黑名单",
}

# Windows shell UI that should never be quizzed: it is not "an app the user
# opened to have fun", and quizzing it would make the desktop unusable.
SYSTEM_EXEMPT_PROCESSES = frozenset({
    "startmenuexperiencehost.exe",
    "searchhost.exe",
    "shellexperiencehost.exe",
    "lockapp.exe",
    "logonui.exe",
    "textinputhost.exe",
    "dwm.exe",
    "sihost.exe",
})


def is_system_exempt_process(proc_name: str) -> bool:
    return (proc_name or "").strip().lower() in SYSTEM_EXEMPT_PROCESSES


# -- configuration -----------------------------------------------------------

def program_identity(proc_name: str, proc_path: str) -> str:
    """Stable identity of an executable, shared by all of its windows.

    Uses the normalized full path when available (so helper processes and
    windows of the same executable group together), otherwise its file name.
    """
    path = (proc_path or "").strip().strip('"').replace("/", "\\").lower()
    if path:
        return path
    return (proc_name or "").strip().lower()


def normalize_program_entry(raw: str) -> str:
    s = (raw or "").strip().strip('"').strip("'")
    if not s:
        return ""
    return s.replace("/", "\\").lower()


def clean_program_list(items: Iterable[Any]) -> List[str]:
    out: List[str] = []
    seen = set()
    for item in items or ():
        value = normalize_program_entry(str(item))
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def clean_url_list(items: Iterable[Any]) -> List[str]:
    out: List[str] = []
    seen = set()
    for item in items or ():
        value = normalize_url(str(item))
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


@dataclass
class DailyConfig:
    enabled: bool = False
    block_scope: str = "all"
    program_whitelist: List[str] = field(default_factory=list)
    url_whitelist: List[str] = field(default_factory=list)
    program_blacklist: List[str] = field(default_factory=list)
    url_blacklist: List[str] = field(default_factory=list)
    timer_minutes: int = DEFAULT_TIMER_MINUTES
    grace_seconds: int = DEFAULT_GRACE_SECONDS
    anim_mode: str = "full"
    anim_speed: str = "normal"

    def normalized(self) -> "DailyConfig":
        try:
            timer = int(self.timer_minutes)
        except Exception:
            timer = DEFAULT_TIMER_MINUTES
        timer = max(0, min(MAX_TIMER_MINUTES, timer))
        try:
            grace = int(self.grace_seconds)
        except Exception:
            grace = DEFAULT_GRACE_SECONDS
        grace = max(0, min(MAX_GRACE_SECONDS, grace))
        mode = self.anim_mode if self.anim_mode in ANIM_MODES else "full"
        speed = self.anim_speed if self.anim_speed in ANIM_SPEEDS else "normal"
        scope = self.block_scope if self.block_scope in BLOCK_SCOPES else "all"
        return replace(
            self,
            enabled=bool(self.enabled),
            block_scope=scope,
            program_whitelist=clean_program_list(self.program_whitelist),
            url_whitelist=clean_url_list(self.url_whitelist),
            program_blacklist=clean_program_list(self.program_blacklist),
            url_blacklist=clean_url_list(self.url_blacklist),
            timer_minutes=timer,
            grace_seconds=grace,
            anim_mode=mode,
            anim_speed=speed,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: Any) -> "DailyConfig":
        if not isinstance(data, dict):
            return cls()
        def _list(key: str) -> List[Any]:
            value = data.get(key)
            return list(value) if isinstance(value, list) else []
        return cls(
            enabled=bool(data.get("enabled", False)),
            block_scope=str(data.get("block_scope", "all") or "all"),
            program_whitelist=_list("program_whitelist"),
            url_whitelist=_list("url_whitelist"),
            program_blacklist=_list("program_blacklist"),
            url_blacklist=_list("url_blacklist"),
            timer_minutes=data.get("timer_minutes", DEFAULT_TIMER_MINUTES),
            grace_seconds=data.get("grace_seconds", DEFAULT_GRACE_SECONDS),
            anim_mode=str(data.get("anim_mode", "full") or "full"),
            anim_speed=str(data.get("anim_speed", "normal") or "normal"),
        ).normalized()

    @classmethod
    def load(cls, path: Path) -> "DailyConfig":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            return cls()
        return cls.from_dict(data)

    def save(self, path: Path) -> None:
        path = Path(path)
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(
                json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except Exception:
            pass


# -- whitelist matching --------------------------------------------------------

def is_program_whitelisted(proc_name: str, proc_path: str, whitelist: Iterable[str]) -> bool:
    name = (proc_name or "").strip().lower()
    path = (proc_path or "").replace("/", "\\").lower()
    for entry in whitelist or ():
        e = normalize_program_entry(str(entry))
        if not e:
            continue
        if "\\" in e:
            if path and path == e:
                return True
        else:
            target = e if e.endswith(".exe") else e + ".exe"
            if name == target:
                return True
    return False


def url_host(url: str) -> str:
    n = normalize_url(url)
    if not n:
        return ""
    try:
        return (urlsplit(n).hostname or "").lower()
    except Exception:
        return ""


# Multi-label public suffixes treated as one suffix when reducing a bare host
# to its registrable domain (simplified public suffix list).  The fallback is
# the last two labels.
_TWO_PART_SUFFIXES = frozenset({
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn", "mil.cn",
    "com.hk", "net.hk", "org.hk", "gov.hk", "edu.hk",
    "com.tw", "net.tw", "org.tw", "gov.tw", "edu.tw",
    "com.mo",
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "net.uk",
    "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp",
    "co.kr", "or.kr", "go.kr",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "com.sg", "net.sg", "org.sg", "edu.sg", "gov.sg",
    "com.my", "com.vn", "com.ph", "co.id", "co.th", "co.in", "co.nz",
    "co.za", "com.br", "com.mx", "com.ru", "com.tr", "com.ua",
    # Shared hosting: each subdomain is a different owner's site.
    "github.io", "gitlab.io", "vercel.app", "netlify.app", "pages.dev",
    "workers.dev", "web.app", "appspot.com", "blogspot.com",
    "wordpress.com", "tumblr.com", "herokuapp.com", "azurewebsites.net",
    "cloudfront.net", "firebaseapp.com",
})


def registrable_host(host: str) -> str:
    """Reduce a hostname to its registrable domain (simplified eTLD+1)."""
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return ""
    if h.startswith("[") or ":" in h:
        return h  # IPv6 literal
    labels = [p for p in h.split(".") if p]
    if len(labels) <= 2:
        return ".".join(labels)
    if len(labels) == 4 and all(p.isdigit() for p in labels):
        return ".".join(labels)  # IPv4 literal
    if ".".join(labels[-2:]) in _TWO_PART_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _site_rule_host(url: str, entries: Iterable[str]) -> str:
    """Most specific host-only rule entry covering ``url``'s host, or ``""``."""
    host = url_host(url)
    if not host:
        return ""
    best = ""
    for entry in entries or ():
        n = normalize_url(str(entry))
        if not n:
            continue
        try:
            parts = urlsplit(n)
        except Exception:
            continue
        if parts.path not in ("", "/") or parts.query:
            continue  # exact-page rule, not a site rule
        entry_host = (parts.hostname or "").lower()
        if not entry_host:
            continue
        if host == entry_host or host.endswith("." + entry_host):
            if len(entry_host) > len(best):
                best = entry_host
    return best


def url_site_key(url: str, blacklist: Iterable[str] = ()) -> str:
    """The "site" a browser page belongs to; browser admissions are keyed by it.

    * A host-only blacklist rule defines the site (the most specific rule
      wins): ``bilibili.com`` puts ``www.`` / ``search.`` / ``t.`` /
      ``live.bilibili.com`` into the same site — one entry quiz, one timer.
      Blacklist rules are the only rules that can force a quiz over a
      whitelist rule, so they alone decide how blocked pages are grouped.
    * Otherwise the registrable domain is used, so ``www.example.com`` and
      ``m.example.com`` still count as one site.
    """
    host = url_host(url)
    if not host:
        return ""
    rule = _site_rule_host(url, blacklist)
    if rule:
        return rule
    return registrable_host(host)


def is_url_whitelisted(url: str, whitelist: Iterable[str]) -> bool:
    """Match a URL against whitelist (or blacklist) entries.

    * An entry without a path/query (e.g. ``chat.deepseek.com``) is a site rule:
      it matches the host itself and any subdomain.
    * An entry with a path or query matches that URL only (same rules as the
      focus-mode whitelist: fragment and trailing slash are ignored).
    """
    if _site_rule_host(url, whitelist):
        return True
    if not normalize_url(url):
        return False
    for entry in whitelist or ():
        n = normalize_url(str(entry))
        if not n:
            continue
        try:
            parts = urlsplit(n)
        except Exception:
            continue
        if parts.path in ("", "/") and not parts.query:
            continue  # host-only rule already checked above
        if urls_match(url, n):
            return True
    return False


# -- foreground observations / decisions ---------------------------------------

@dataclass
class ForegroundInfo:
    hwnd: int = 0
    root_hwnd: int = 0
    proc_name: str = ""
    proc_path: str = ""
    title: str = ""
    is_browser: bool = False
    url: str = ""
    exempt: bool = False


@dataclass
class Decision:
    action: str = "skip"          # skip | allow | quiz_entry | quiz_timer
    payload: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Admission:
    key: Tuple
    hwnd: int
    label: str
    kind: str                     # "app" | "web"
    used_seconds: float = 0.0
    windows: Set[int] = field(default_factory=set)   # live root windows (apps)


class DailyEngine:
    def __init__(
        self,
        config: Optional[DailyConfig] = None,
        is_window_fn: Optional[Callable[[int], bool]] = None,
    ):
        self._lock = threading.RLock()
        self._config = (config or DailyConfig()).normalized()
        self._is_window = is_window_fn or (lambda hwnd: bool(hwnd))
        self._admissions: Dict[Tuple, Admission] = {}
        self._pending: Optional[Dict[str, Any]] = None
        # (key, seconds) the foreground target has been waiting out the entry
        # grace period (so brief foreground flashes — e.g. the WeChat/QQ
        # screenshot overlay — do not trigger the quiz).
        self._dwell: Tuple[Optional[Tuple], float] = (None, 0.0)

    # -- config ------------------------------------------------------------
    @property
    def config(self) -> DailyConfig:
        with self._lock:
            return self._config

    def update_config(self, config: DailyConfig) -> None:
        cfg = config.normalized()
        with self._lock:
            old = self._config
            self._config = cfg
            if not cfg.enabled:
                self._admissions.clear()
                self._pending = None
                self._dwell = (None, 0.0)
                return
            if (
                old.enabled != cfg.enabled
                or old.block_scope != cfg.block_scope
                or old.program_whitelist != cfg.program_whitelist
                or old.url_whitelist != cfg.url_whitelist
                or old.program_blacklist != cfg.program_blacklist
                or old.url_blacklist != cfg.url_blacklist
                or old.timer_minutes != cfg.timer_minutes
            ):
                # List/scope/timer changes take effect cleanly: re-evaluate
                # every open window on the next tick.
                self._admissions.clear()
                self._pending = None
                self._dwell = (None, 0.0)
            elif old.grace_seconds != cfg.grace_seconds:
                self._dwell = (None, 0.0)

    def reset(self) -> None:
        with self._lock:
            self._admissions.clear()
            self._pending = None
            self._dwell = (None, 0.0)

    # -- state helpers -----------------------------------------------------
    @property
    def admissions(self) -> Dict[Tuple, Admission]:
        with self._lock:
            return dict(self._admissions)

    def has_pending(self) -> bool:
        with self._lock:
            return self._pending is not None

    def _prune_alive_locked(self) -> None:
        for key, adm in list(self._admissions.items()):
            if adm.kind == "app":
                # A program stays admitted while any of its windows is alive;
                # once every window was closed, reopening asks for a new quiz.
                adm.windows = {h for h in adm.windows if self._is_window(h)}
                if not adm.windows:
                    self._admissions.pop(key, None)
            elif not self._is_window(adm.hwnd):
                self._admissions.pop(key, None)

    def _entry_payload(self, info: ForegroundInfo, key: Tuple, label: str) -> Dict[str, Any]:
        return {
            "kind": "entry",
            "key": key,
            "hwnd": info.hwnd,
            "root_hwnd": info.root_hwnd,
            "label": label,
            "process": info.proc_name,
            "title": info.title,
            "url": info.url,
            "at": time.strftime("%H:%M:%S"),
        }

    def _account_locked(
        self, adm: Admission, cfg: DailyConfig, dt: float, info: ForegroundInfo
    ) -> Decision:
        adm.used_seconds += dt
        limit = cfg.timer_minutes * 60.0
        if limit > 0 and adm.used_seconds >= limit:
            payload = {
                "kind": "timer",
                "key": adm.key,
                "hwnd": adm.hwnd,
                "root_hwnd": info.root_hwnd,
                "label": adm.label,
                "process": info.proc_name,
                "title": info.title,
                "url": info.url,
                "minutes": int(cfg.timer_minutes),
                "at": time.strftime("%H:%M:%S"),
            }
            self._pending = payload
            return Decision("quiz_timer", payload)
        return Decision("allow")

    # -- list matching (shared by whitelist and blacklist) ------------------
    def _program_in(self, info: ForegroundInfo, entries: Iterable[str]) -> bool:
        return is_program_whitelisted(info.proc_name, info.proc_path, entries)

    def _is_target_app(self, info: ForegroundInfo, cfg: DailyConfig) -> bool:
        """Should this non-browser app be quizzed / timed under ``cfg``?"""
        if self._program_in(info, cfg.program_blacklist):
            return True
        if self._program_in(info, cfg.program_whitelist):
            return False
        return cfg.block_scope == "all"

    def _is_target_url(self, info: ForegroundInfo, cfg: DailyConfig) -> bool:
        """Should this browser page be quizzed / timed under ``cfg``?"""
        if self._program_in(info, cfg.program_blacklist):
            return True
        if is_url_whitelisted(info.url, cfg.url_blacklist):
            return True
        if self._program_in(info, cfg.program_whitelist):
            return False
        if is_url_whitelisted(info.url, cfg.url_whitelist):
            return False
        return cfg.block_scope == "all"

    def _entry_decision(
        self, key: Tuple, info: ForegroundInfo, label: str, cfg: DailyConfig, dt: float
    ) -> Decision:
        """Ask for the entry quiz once the target stayed foreground for the grace."""
        if self._dwell[0] != key:
            self._dwell = (key, 0.0)
        elapsed = self._dwell[1] + dt
        self._dwell = (key, elapsed)
        if elapsed + 1e-9 < float(cfg.grace_seconds):
            # Still inside the grace window: treat as a normal app switch.
            return Decision("allow")
        payload = self._entry_payload(info, key, label)
        self._pending = payload
        return Decision("quiz_entry", payload)

    # -- the tick ----------------------------------------------------------
    def tick(self, info: Optional[ForegroundInfo], now: float, dt: float) -> Decision:
        with self._lock:
            cfg = self._config
            if not cfg.enabled:
                self._dwell = (None, 0.0)
                return Decision("skip")
            self._prune_alive_locked()
            if self._pending is not None:
                return Decision("skip")
            if info is None or info.exempt or not info.hwnd:
                self._dwell = (None, 0.0)
                return Decision("allow")
            if is_system_exempt_process(info.proc_name):
                self._dwell = (None, 0.0)
                return Decision("allow")
            dt = max(0.0, min(float(dt), 2.0))

            if info.is_browser:
                site = url_site_key(info.url, cfg.url_blacklist)
                if not site:
                    # New tab / edge:// / about:blank: nothing to ask yet.
                    self._dwell = (None, 0.0)
                    return Decision("allow")
                # Leaving a site revokes that site's admission in this window,
                # so coming back to it later asks for a fresh entry quiz.
                # Moving between pages or subdomains of the same site (e.g.
                # www.bilibili.com -> t.bilibili.com) keeps the admission.
                for key in list(self._admissions):
                    if key[0] == "web" and key[1] == info.hwnd and key[2] != site:
                        self._admissions.pop(key, None)
                if not self._is_target_url(info, cfg):
                    # A whitelisted page inside an admitted site (e.g. an
                    # exact-page whitelist entry) does not revoke the site's
                    # admission; it is simply allowed on its own.
                    self._dwell = (None, 0.0)
                    return Decision("allow")
                key = ("web", info.hwnd, site)
                adm = self._admissions.get(key)
                if adm is None:
                    return self._entry_decision(key, info, site, cfg, dt)
                self._dwell = (None, 0.0)
                return self._account_locked(adm, cfg, dt, info)

            root = info.root_hwnd or info.hwnd
            key = ("app", program_identity(info.proc_name, info.proc_path))
            if not self._is_target_app(info, cfg):
                self._admissions.pop(key, None)
                self._dwell = (None, 0.0)
                return Decision("allow")
            adm = self._admissions.get(key)
            if adm is None:
                proc = (info.proc_name or "").strip()
                label = proc[:-4] if proc.lower().endswith(".exe") else proc
                label = label or info.title[:24] or "这个应用"
                return self._entry_decision(key, info, label, cfg, dt)
            if root:
                adm.windows.add(root)
            self._dwell = (None, 0.0)
            return self._account_locked(adm, cfg, dt, info)

    # -- pending quiz resolution -------------------------------------------
    def approve_pending(self) -> Optional[Dict[str, Any]]:
        """Entry quiz solved: grant the admission and clear the pending item."""
        with self._lock:
            p = self._pending
            self._pending = None
            if not p or p.get("kind") != "entry":
                return p
            key = p["key"]
            windows: Set[int] = set()
            for h in (p.get("root_hwnd"), p.get("hwnd")):
                try:
                    hwnd_i = int(h or 0)
                except Exception:
                    hwnd_i = 0
                if hwnd_i:
                    windows.add(hwnd_i)
            self._admissions[key] = Admission(
                key=key, hwnd=int(p.get("hwnd", 0) or 0),
                label=str(p.get("label", "")), kind=str(key[0]),
                windows=windows,
            )
            return p

    def resolve_timer_pending(self) -> Optional[Dict[str, Any]]:
        """Timed-reminder quiz solved: revoke the admission, return the target."""
        with self._lock:
            p = self._pending
            self._pending = None
            if not p:
                return None
            if p.get("kind") == "timer":
                self._admissions.pop(p.get("key"), None)
            return p

    def cancel_pending(self) -> None:
        with self._lock:
            self._pending = None
