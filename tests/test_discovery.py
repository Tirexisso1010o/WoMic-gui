"""Tests for client discovery, ALSA probing and the downloader."""

from __future__ import annotations

import functools
import http.server
import os
import socket
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from womic_gui import discovery

CARDS = """\
--- no soundcards ---
 0 [PCH            ]: HDA-Intel - HDA Intel PCH
                      HDA Intel PCH at 0xdf240000 irq 128
 1 [Loopback       ]: Loopback - Loopback
                      Loopback 1
"""

MODULES = """\
 0 snd_hda_intel
 1 snd_aloop
"""


class AlsaParsingTests(unittest.TestCase):
    def test_parses_cards(self):
        cards = discovery.parse_alsa_cards(CARDS)
        self.assertEqual([card["id"] for card in cards], ["PCH", "Loopback"])
        self.assertEqual(cards[1]["index"], "1")
        self.assertEqual(cards[0]["driver"], "HDA-Intel")
        self.assertEqual(cards[0]["name"], "HDA Intel PCH")

    def test_ignores_continuation_lines(self):
        self.assertEqual(len(discovery.parse_alsa_cards(CARDS)), 2)

    def test_no_soundcards_is_empty_not_an_error(self):
        self.assertEqual(discovery.parse_alsa_cards("--- no soundcards ---\n"), [])

    def test_parses_modules(self):
        self.assertEqual(
            discovery.parse_alsa_modules(MODULES),
            [("0", "snd_hda_intel"), ("1", "snd_aloop")],
        )


class ProbeTests(unittest.TestCase):
    """probe_tcp is how 'Check phone' tells network problems from audio ones."""

    def test_open_port_is_reachable(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        self.addCleanup(server.close)
        ok, message = discovery.probe_tcp("127.0.0.1", port, timeout=3)
        self.assertTrue(ok, message)
        self.assertIn(str(port), message)

    def test_closed_port_is_reported_with_the_host_and_port(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()  # nothing listens there any more
        ok, message = discovery.probe_tcp("127.0.0.1", port, timeout=1)
        self.assertFalse(ok)
        self.assertIn(str(port), message)
        self.assertIn("not reachable", message)


class LoopbackDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_loaded_when_snd_aloop_is_listed(self):
        self.assertTrue(discovery.loopback_loaded(self.write("modules", MODULES)))

    def test_not_loaded_without_snd_aloop(self):
        path = self.write("modules2", " 0 snd_hda_intel\n")
        self.assertFalse(discovery.loopback_loaded(path))

    def test_missing_proc_file_is_not_loaded(self):
        self.assertFalse(discovery.loopback_loaded(self.root / "absent"))

    def test_loopback_card_found_by_id(self):
        card = discovery.loopback_card(self.write("cards", CARDS))
        assert card is not None  # narrowing for type checkers
        self.assertEqual(card["index"], "1")

    def test_loopback_card_absent(self):
        path = self.write("cards2", " 0 [PCH ]: HDA-Intel - HDA Intel PCH\n")
        self.assertIsNone(discovery.loopback_card(path))


class HomeIsolated(unittest.TestCase):
    """Point $HOME at an empty temp dir so a real client in ~/Downloads cannot leak in."""

    def setUp(self):
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self._old_home = os.environ.get("HOME")
        os.environ["HOME"] = self._home.name
        self.addCleanup(self._restore_home)

    def _restore_home(self):
        if self._old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._old_home


class ClientSearchTests(HomeIsolated):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_explicit_path_wins(self):
        client = self.root / "micclient-x86_64.AppImage"
        client.write_bytes(b"x")
        self.assertEqual(discovery.find_client_binary(client), client)

    def test_explicit_missing_path_returns_none(self):
        self.assertIsNone(discovery.find_client_binary(self.root / "nope"))

    def test_search_dir_is_used(self):
        client = self.root / "micclient-x86_64.AppImage"
        client.write_bytes(b"x")
        import os

        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            self.assertEqual(discovery.find_client_binary(), client)
        finally:
            os.chdir(cwd)

    def test_alternate_names_are_picked_up(self):
        import os

        client = self.root / "micclient-x86_64-v1.AppImage"
        client.write_bytes(b"x")
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            self.assertEqual(discovery.find_client_binary(), client)
        finally:
            os.chdir(cwd)

    def test_nothing_found(self):
        import os

        empty = self.root / "empty"
        empty.mkdir()
        cwd = os.getcwd()
        os.chdir(empty)
        try:
            self.assertIsNone(discovery.find_client_binary(extra_dirs=(empty,)))
        finally:
            os.chdir(cwd)

    def test_search_dirs_are_unique(self):
        dirs = discovery.search_dirs(extra=(Path("/opt/womic"),))
        self.assertEqual(len(dirs), len(set(dirs)))

    def test_is_appimage_checks_elf_magic(self):
        elf = self.root / "elf"
        elf.write_bytes(b"\x7fELF" + b"\0" * 20)
        html = self.root / "html"
        html.write_bytes(b"<html>nope")
        self.assertTrue(discovery.is_appimage(elf))
        self.assertFalse(discovery.is_appimage(html))
        self.assertFalse(discovery.is_appimage(self.root / "missing"))

    def test_ensure_executable_adds_the_bit(self):
        path = self.root / "bin"
        path.write_bytes(b"\x7fELF")
        path.chmod(0o644)
        self.assertTrue(discovery.ensure_executable(path))
        self.assertTrue(path.stat().st_mode & stat.S_IXUSR)


class _Silent(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass  # keep the test output clean


class DownloadTests(unittest.TestCase):
    """The downloader runs against a local HTTP server, no real network."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.served = Path(cls.tmp.name) / "served"
        cls.served.mkdir()
        (cls.served / "client.bin").write_bytes(b"\x7fELF" + b"\0" * 4096)
        (cls.served / "error.html").write_bytes(b"<html>captive portal</html>")
        handler = functools.partial(_Silent, directory=str(cls.served))
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def download(self, name: str, dest: Path, **kwargs):
        url = f"http://127.0.0.1:{self.port}/{name}"
        return discovery.download_client(dest, url, **kwargs)

    def test_downloads_and_marks_executable(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "micclient-x86_64.AppImage"
        seen: list[tuple[int, int]] = []
        result = self.download("client.bin", dest, progress=lambda a, b: seen.append((a, b)))
        self.assertEqual(result, dest)
        self.assertTrue(discovery.is_appimage(dest))
        self.assertTrue(dest.stat().st_mode & stat.S_IXUSR)
        self.assertTrue(seen, "progress callback was never called")
        self.assertEqual(seen[-1][0], 4100)
        self.assertEqual(list(Path(tmp.name).glob("*.part")), [])

    def test_html_error_page_is_rejected_and_leaves_nothing_behind(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "micclient-x86_64.AppImage"
        with self.assertRaises(RuntimeError):
            self.download("error.html", dest)
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_name(dest.name + ".part").exists())

    def test_http_error_is_clean(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "client"
        with self.assertRaises(Exception) as ctx:
            self.download("missing.bin", dest)
        close = getattr(ctx.exception, "close", None)
        if callable(close):  # HTTPError keeps the socket open
            close()
        self.assertFalse(dest.exists())


class SystemReportTests(HomeIsolated):
    def test_report_has_the_expected_checks(self):
        report = discovery.system_report()
        names = [check.name for check in report.checks]
        for expected in ("WO Mic client", "arecord", "aplay", "Privilege helper"):
            self.assertIn(expected, names)
        self.assertIsInstance(report.ok, bool)

    def test_report_renders_every_line(self):
        report = discovery.system_report()
        text = report.render()
        for check in report.checks:
            self.assertIn(check.name, text)

    def test_missing_client_is_a_critical_failure(self):
        report = discovery.system_report(client_path="/definitely/not/here/micclient")
        client_check = next(c for c in report.checks if c.name == "WO Mic client")
        self.assertFalse(client_check.ok)
        self.assertEqual(client_check.level, discovery.LEVEL_FAIL)
        self.assertTrue(report.critical_failures)

    def test_fake_client_is_accepted(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "micclient-x86_64.AppImage"
        path.write_bytes(b"\x7fELF" + b"\0" * 64)
        path.chmod(0o644)
        report = discovery.system_report(client_path=path)
        client_check = next(c for c in report.checks if c.name == "WO Mic client")
        self.assertTrue(client_check.ok, client_check.detail)

    def test_format_bytes(self):
        self.assertEqual(discovery.format_bytes(512), "512 B")
        self.assertEqual(discovery.format_bytes(2048), "2.0 KiB")
        self.assertEqual(discovery.format_bytes(5 * 1024**2), "5.0 MiB")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
