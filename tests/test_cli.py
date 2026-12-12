"""Tests for the CLI modes (--check, --devices, --connect), run for real."""

from __future__ import annotations

import contextlib
import io
import json
import signal
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from womic_gui import __main__ as cli


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def write_stub(directory: Path, exit_code: int) -> Path:
    path = directory / "micclient-x86_64.AppImage"
    path.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "print('fake connected', flush=True)\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class CheckModeTests(unittest.TestCase):
    def test_json_report_is_parseable(self):
        code, out, _err = run_cli(["--check", "--json"])
        payload = json.loads(out)
        self.assertIn("ok", payload)
        self.assertTrue(payload["checks"])
        for check in payload["checks"]:
            self.assertIn("name", check)
            self.assertIn("level", check)
        self.assertIn(code, (cli.EXIT_OK, cli.EXIT_PROBLEM))

    def test_text_report_mentions_the_client_and_the_loopback(self):
        _code, out, _err = run_cli(["--check"])
        self.assertIn("system report", out)
        self.assertIn("WO Mic client", out)

    def test_missing_client_path_is_a_blocking_issue(self):
        code, out, _err = run_cli(["--check", "--client", "/no/such/client", "--json"])
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(code, cli.EXIT_PROBLEM)


class DevicesModeTests(unittest.TestCase):
    def test_lists_the_documented_loopback_device(self):
        code, out, _err = run_cli(["--devices"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("hw:CARD=Loopback,DEV=1,SUBDEV=0", out)
        self.assertIn("official WO Mic instructions", out)


class ConnectModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # cmd_connect installs signal handlers; put ours back afterwards.
        self._handlers = {
            sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)
        }
        self.addCleanup(self._restore_handlers)

    def _restore_handlers(self):
        for sig, handler in self._handlers.items():
            signal.signal(sig, handler)

    def test_bad_target_is_a_usage_error(self):
        code, _out, err = run_cli(["--connect", "Wifi", "not-an-ip"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("not a valid IPv4", err)

    def test_unknown_transport_is_a_usage_error(self):
        code, _out, err = run_cli(["--connect", "telepathy", "1.2.3.4"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("Unknown transport", err)

    def test_missing_client_is_a_usage_error(self):
        code, _out, err = run_cli(
            ["--connect", "Wifi", "1.2.3.4", "--client", str(self.root / "nope")]
        )
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("not found", err)

    def test_successful_run_streams_the_client_output(self):
        stub = write_stub(self.root, 0)
        code, out, _err = run_cli(
            ["--connect", "bt", "1A:2B:3C:4D:5E:6F", "--client", str(stub)]
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("[client] fake connected", out)
        self.assertIn("-t Bluetooth 1a:2b:3c:4d:5e:6f", out)
        self.assertIn("client exited with code 0", out)

    def test_client_failure_propagates_as_exit_code_three(self):
        stub = write_stub(self.root, 7)
        code, out, _err = run_cli(["--connect", "Wifi", "1.2.3.4", "--client", str(stub)])
        self.assertEqual(code, cli.EXIT_CLIENT_FAILED)
        self.assertIn("client exited with code 7", out)


class ArgumentTests(unittest.TestCase):
    def test_version_exits_zero(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
            cli.main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("WoMic-gui", out.getvalue())

    def test_parser_documents_the_client_source(self):
        text = cli.build_parser().format_help()
        self.assertIn("--connect", text)
        self.assertIn("wolicheng.com", text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
