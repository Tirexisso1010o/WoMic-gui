"""Unit tests for settings persistence."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from womic_gui.config import MAX_RECENT_HOSTS, Settings, config_path


class SettingsRoundTripTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "sub" / "config.json"

    def test_save_creates_parents_and_round_trips(self):
        settings = Settings(wifi_host="192.168.1.7", transport="Bluetooth", bt_address="aa:bb:cc:dd:ee:ff")
        settings.auto_scroll = False
        settings.record_seconds = 12
        saved = settings.save(self.path)
        self.assertEqual(saved, self.path)
        self.assertTrue(self.path.is_file())

        loaded = Settings.load(self.path)
        self.assertEqual(loaded.wifi_host, "192.168.1.7")
        self.assertEqual(loaded.transport, "Bluetooth")
        self.assertFalse(loaded.auto_scroll)
        self.assertEqual(loaded.record_seconds, 12)

    def test_no_temp_file_left_behind(self):
        Settings().save(self.path)
        leftovers = list(self.path.parent.glob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_missing_file_gives_defaults(self):
        self.assertEqual(Settings.load(self.path).wifi_host, "")

    def test_corrupt_file_gives_defaults_instead_of_raising(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(Settings.load(self.path).transport, "Wifi")

    def test_unknown_and_wrong_typed_keys_are_ignored(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps(
                {
                    "wifi_host": 19216817,
                    "unknown_key": "nope",
                    "auto_scroll": "yes",
                    "record_seconds": "fifteen",
                    "transport": "Telepathy",
                    "recent_hosts": ["192.168.1.1", 42],
                }
            ),
            encoding="utf-8",
        )
        loaded = Settings.load(self.path)
        self.assertEqual(loaded.wifi_host, "19216817")
        self.assertTrue(loaded.auto_scroll)
        self.assertEqual(loaded.record_seconds, Settings().record_seconds)
        self.assertEqual(loaded.transport, "Wifi")  # invalid transport repaired
        self.assertEqual(loaded.recent_hosts, ["192.168.1.1", "42"])

    def test_recent_hosts_are_deduped_and_capped(self):
        settings = Settings()
        for index in range(MAX_RECENT_HOSTS + 4):
            settings.push_recent_host(f"10.0.0.{index}")
        settings.push_recent_host("10.0.0.5")  # move an old entry to the front
        self.assertEqual(len(settings.recent_hosts), MAX_RECENT_HOSTS)
        self.assertEqual(settings.recent_hosts[0], "10.0.0.5")
        self.assertEqual(len(set(settings.recent_hosts)), len(settings.recent_hosts))

    def test_target_follows_transport(self):
        settings = Settings(transport="Wifi", wifi_host="1.2.3.4", bt_address="aa:bb:cc:dd:ee:ff")
        self.assertEqual(settings.target(), "1.2.3.4")
        settings.transport = "Bluetooth"
        self.assertEqual(settings.target(), "aa:bb:cc:dd:ee:ff")


class ConfigPathTests(unittest.TestCase):
    def test_respects_xdg_config_home(self):
        import os

        old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = "/tmp/xdg-test"
        try:
            self.assertEqual(str(config_path()), "/tmp/xdg-test/womic-gui/config.json")
        finally:
            if old is None:
                del os.environ["XDG_CONFIG_HOME"]
            else:
                os.environ["XDG_CONFIG_HOME"] = old


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
