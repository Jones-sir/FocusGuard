# -*- coding: utf-8 -*-
"""Focus mode (whitelist) domain objects: URL matching, session, grace timer."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional
from urllib.parse import urlsplit, urlunsplit

DEFAULT_DURATION_MIN = 45
MAX_DURATION_MIN = 240


def normalize_url(raw: str) -> str:
    """Canonical form used only for comparison, never for navigation.

    * adds ``https://`` when the scheme is missing;
    * lower-cases scheme and host, removes default ports;
    * drops the fragment (``#...``) but keeps the query string, because some
      sites use query parameters to identify a conversation;
    * strips a trailing slash on non-root paths.
    Returns "" for anything that is not http(s) with a host.
    """
    s = (raw or "").strip().strip('"').strip("'")
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        p = urlsplit(s)
        scheme = p.scheme.lower()
        host = (p.hostname or "").lower()
        port = p.port
    except Exception:
        return ""
    if scheme not in ("http", "https") or not host:
        return ""
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = p.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit((scheme, netloc, path, p.query, ""))


def urls_match(current: str, allowed: str) -> bool:
    a = normalize_url(allowed)
    if not a or not (current or "").strip():
        return False
    c = normalize_url(current)
    if c and c == a:
        return True
    # Browsers often hide the scheme in the address bar (Edge shows
    # "example.com/path" instead of "http://example.com/path").  When the
    # observed value has no scheme, accept a match under either http/https.
    raw = (current or "").strip()
    if "://" not in raw:
        tail = raw.lstrip("/")
        for scheme in ("http://", "https://"):
            if normalize_url(scheme + tail) == a:
                return True
    return False


def display_url(url: str, max_len: int = 56) -> str:
    n = normalize_url(url) or (url or "")
    n = n.replace("https://", "").replace("http://", "")
    if len(n) > max_len:
        n = n[: max_len - 1] + "…"
    return n


@dataclass
class FocusSession:
    allowed_url: str
    allowed_hwnd: int = 0
    started_at: float = 0.0          # epoch seconds
    ends_at: float = 0.0             # epoch seconds, 0 = unlimited
    duration_min: int = 0            # 0 = unlimited
    title: str = ""
    violations: int = 0
    on_task_seconds: float = 0.0

    @property
    def unlimited(self) -> bool:
        return self.duration_min <= 0 or self.ends_at <= 0

    def remaining(self, now: Optional[float] = None) -> int:
        """Remaining seconds; -1 means unlimited; 0 means expired."""
        if self.unlimited:
            return -1
        now = time.time() if now is None else now
        return max(0, int(self.ends_at - now))

    def expired(self, now: Optional[float] = None) -> bool:
        if self.unlimited:
            return False
        now = time.time() if now is None else now
        return now >= self.ends_at

    def elapsed_minutes(self, now: Optional[float] = None) -> float:
        now = time.time() if now is None else now
        end = min(now, self.ends_at) if not self.unlimited else now
        return max(0.0, (end - self.started_at) / 60.0)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FocusSession":
        if not isinstance(data, dict):
            raise ValueError("invalid session")
        allowed = normalize_url(str(data.get("allowed_url", "")))
        if not allowed:
            raise ValueError("invalid allowed_url")
        return cls(
            allowed_url=allowed,
            allowed_hwnd=int(data.get("allowed_hwnd", 0) or 0),
            started_at=float(data.get("started_at", 0.0) or 0.0),
            ends_at=float(data.get("ends_at", 0.0) or 0.0),
            duration_min=int(data.get("duration_min", 0) or 0),
            title=str(data.get("title", "") or ""),
            violations=int(data.get("violations", 0) or 0),
            on_task_seconds=float(data.get("on_task_seconds", 0.0) or 0.0),
        )


class ViolationTimer:
    """Turns a stream of on/off-task observations into one delayed alert.

    A short grace period avoids nagging on accidental flickers (Alt+Tab, Start
    menu, the popup itself).  After firing it stays quiet until ``reset()``.
    """

    def __init__(self, grace: float = 1.5):
        self.grace = grace
        self._since: Optional[float] = None
        self._fired = False

    def update(self, now: float, on_task: bool) -> bool:
        if on_task:
            self._since = None
            self._fired = False
            return False
        if self._fired:
            return False
        if self._since is None:
            self._since = now
            return False
        if now - self._since >= self.grace:
            self._fired = True
            return True
        return False

    def reset(self) -> None:
        self._since = None
        self._fired = False
