# -*- coding: utf-8 -*-
"""Notification sound fallback logic."""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from focusguard import sound  # noqa: E402


class SoundTests(unittest.TestCase):
    def test_alias_played(self):
        fake = types.SimpleNamespace(
            SND_ALIAS=0x10000, SND_ASYNC=0x1, MB_ICONASTERISK=0x40,
            PlaySound=mock.Mock(return_value=True),
            MessageBeep=mock.Mock(return_value=True),
        )
        with mock.patch.dict(sys.modules, {"winsound": fake}):
            self.assertTrue(sound.play_notification_sound())
        self.assertEqual(fake.PlaySound.call_args[0][0], "SystemNotification")
        self.assertFalse(fake.MessageBeep.called)

    def test_falls_back_to_beep(self):
        fake = types.SimpleNamespace(
            SND_ALIAS=1, SND_ASYNC=2, MB_ICONASTERISK=0x40,
            PlaySound=mock.Mock(side_effect=RuntimeError("no device")),
            MessageBeep=mock.Mock(return_value=True),
        )
        with mock.patch.dict(sys.modules, {"winsound": fake}):
            self.assertTrue(sound.play_notification_sound())
        self.assertTrue(fake.MessageBeep.called)

    def test_missing_winsound_is_safe(self):
        with mock.patch.dict(sys.modules, {"winsound": None}):
            self.assertFalse(sound.play_notification_sound())


if __name__ == "__main__":
    unittest.main(verbosity=2)
