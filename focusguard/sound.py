# -*- coding: utf-8 -*-
"""Notification sounds (focus-mode end chime)."""
from __future__ import annotations


def play_notification_sound() -> bool:
    """Play the Windows notification chime asynchronously; never raises."""
    try:
        import winsound
    except Exception:
        return False
    try:
        ok = winsound.PlaySound(
            "SystemNotification",
            winsound.SND_ALIAS | winsound.SND_ASYNC,
        )
        if ok is not False:
            return True
    except Exception:
        pass
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        return True
    except Exception:
        return False
