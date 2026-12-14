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

from unittest import mock

from womic_gui import __main__ as cli
from womic_gui import sound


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
        self.assertIn("Sound server:", out)


class VirtualMicTests(unittest.TestCase):
    """--virtual-mic / --remove-virtual-mic, with the server mocked out."""

    def test_no_sound_server_means_nothing_to_bridge(self):
        stack = sound.Stack(kind=sound.ALSA_ONLY, pactl=None)
        with mock.patch.object(cli.sound, "detect", return_value=stack):
            code, _out, err = run_cli(["--virtual-mic"])
        self.assertEqual(code, cli.EXIT_PROBLEM)
        self.assertIn("nothing needs bridging", err)

    def test_missing_pactl_is_explained(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, version="1.6.9", pactl=None)
        with mock.patch.object(cli.sound, "detect", return_value=stack):
            code, _out, err = run_cli(["--virtual-mic"])
        self.assertEqual(code, cli.EXIT_PROBLEM)
        self.assertIn("pipewire-pulse", err)

    def test_existing_source_is_a_no_op(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, version="1.6.9", pactl="/usr/bin/pactl")
        source = sound.Source("7", "womic_gui", "module-alsa-source.c", "s16le 1ch", "RUNNING",
                              "WoMic-gui")
        with mock.patch.object(cli.sound, "detect", return_value=stack), \
                mock.patch.object(cli.sound, "find_source", return_value=source):
            code, out, _err = run_cli(["--virtual-mic", "--no-native"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("already exists", out)

    def test_creation_flow_reports_the_module_and_source(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, version="1.6.9", pactl="/usr/bin/pactl")
        source = sound.Source("7", "womic_gui", "module-alsa-source.c", "s16le 1ch", "RUNNING",
                              "WoMic-gui")
        with mock.patch.object(cli.sound, "detect", return_value=stack), \
                mock.patch.object(cli.sound, "find_source", side_effect=[None, source]), \
                mock.patch.object(cli.sound, "load_virtual_mic",
                                  return_value=(42, "pactl load-module module-alsa-source device=hw:1,0")), \
                mock.patch.object(cli.sound, "set_default_source", return_value="womic_gui is now the default input"):
            code, out, err = run_cli(["--virtual-mic", "--no-native",
                                      "--device", "hw:CARD=Loopback,DEV=1,SUBDEV=0"])
        self.assertEqual(code, cli.EXIT_OK, err)
        self.assertIn("virtual mic created", out)
        self.assertIn("module 42", out)
        self.assertIn("default input", out)
        self.assertIn("WoMic-gui", out)

    def test_creation_failure_is_reported(self):
        stack = sound.Stack(kind=sound.PULSEAUDIO, version="16.1", pactl="/usr/bin/pactl")
        with mock.patch.object(cli.sound, "detect", return_value=stack), \
                mock.patch.object(cli.sound, "find_source", return_value=None), \
                mock.patch.object(cli.sound, "load_virtual_mic",
                                  side_effect=RuntimeError("Module initialization failed")):
            code, _out, err = run_cli(["--virtual-mic", "--no-native"])
        self.assertEqual(code, cli.EXIT_PROBLEM)
        self.assertIn("Module initialization failed", err)

    def test_remove_flow(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, version="1.6.9", pactl="/usr/bin/pactl")
        module = sound.Module("7", "module-alsa-source", "source_name=womic_gui")
        with mock.patch.object(cli.sound, "detect", return_value=stack), \
                mock.patch.object(cli.sound, "find_module_for_sink", return_value=None), \
                mock.patch.object(cli.sound, "find_module_for_source", return_value=module), \
                mock.patch.object(cli.sound, "unload_module", return_value="unloaded module 7"):
            code, out, _err = run_cli(["--remove-virtual-mic"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("unloaded module 7", out)

    def test_remove_without_a_module(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, version="1.6.9", pactl="/usr/bin/pactl")
        with mock.patch.object(cli.sound, "detect", return_value=stack), \
                mock.patch.object(cli.sound, "find_module_for_sink", return_value=None), \
                mock.patch.object(cli.sound, "find_module_for_source", return_value=None):
            code, out, _err = run_cli(["--remove-virtual-mic"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("nothing to remove", out)


class NativeMicTests(unittest.TestCase):
    """--virtual-mic on the native path: a sink, not a module-alsa-source."""

    STACK = sound.Stack(kind=sound.PIPEWIRE, version="1.4.2", pactl="/usr/bin/pactl")
    ENV = {
        "LD_PRELOAD": "/home/u/.cache/womic-gui/libwomic_redirect.so",
        "ALSA_CONFIG_PATH": "/home/u/.cache/womic-gui/alsa.conf",
        "WOMIC_ALSA_REDIRECT": "womic_gui_redirect",
    }

    def test_creates_the_sink_and_prints_the_environment(self):
        with mock.patch.object(cli.sound, "detect", return_value=self.STACK), \
                mock.patch.object(cli.sound, "sink_exists", return_value=False), \
                mock.patch.object(cli.sound, "create_native_sink",
                                  return_value=(9, "pactl load-module module-null-sink sink_name=womic_gui")), \
                mock.patch.object(cli.sound, "set_default_source",
                                  return_value="womic_gui.monitor is now the default input"), \
                mock.patch.object(cli.sound, "native_env", return_value=self.ENV):
            code, out, err = run_cli(["--virtual-mic", "--native"])
        self.assertEqual(code, cli.EXIT_OK, err)
        self.assertIn("module 9", out)
        self.assertIn("womic_gui.monitor", out)
        self.assertIn("WOMIC_ALSA_REDIRECT=womic_gui_redirect", out)
        self.assertIn("LD_PRELOAD=", out)

    def test_existing_sink_is_a_no_op(self):
        with mock.patch.object(cli.sound, "detect", return_value=self.STACK), \
                mock.patch.object(cli.sound, "sink_exists", return_value=True), \
                mock.patch.object(cli.sound, "create_native_sink") as created, \
                mock.patch.object(cli.sound, "set_default_source", return_value="ok"), \
                mock.patch.object(cli.sound, "native_env", return_value=self.ENV):
            code, out, _err = run_cli(["--virtual-mic", "--native"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("already exists", out)
        created.assert_not_called()

    def test_missing_plugin_is_reported(self):
        with mock.patch.object(cli.sound, "detect", return_value=self.STACK), \
                mock.patch.object(cli.sound, "sink_exists", return_value=True), \
                mock.patch.object(cli.sound, "set_default_source", return_value="ok"), \
                mock.patch.object(cli.sound, "native_env",
                                  side_effect=RuntimeError("install pipewire-alsa")):
            code, _out, err = run_cli(["--virtual-mic", "--native"])
        self.assertEqual(code, cli.EXIT_PROBLEM)
        self.assertIn("pipewire-alsa", err)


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


class MissingTkinterTests(unittest.TestCase):
    """Debian/Ubuntu ship tkinter separately: no traceback, just a fix."""

    def test_gui_mode_explains_the_missing_package(self):
        import womic_gui

        saved_tk = sys.modules.get("tkinter")
        saved_app = sys.modules.pop("womic_gui.app", None)
        saved_attr = getattr(womic_gui, "app", None)
        # `from . import app` falls back to the package attribute, so clear both
        # the cache and the attribute to force a real re-import.
        if saved_attr is not None:
            delattr(womic_gui, "app")
        sys.modules["tkinter"] = None  # makes `import tkinter` raise ImportError
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = cli.main([])
        finally:
            if saved_tk is not None:
                sys.modules["tkinter"] = saved_tk
            else:
                sys.modules.pop("tkinter", None)
            if saved_app is not None:
                sys.modules["womic_gui.app"] = saved_app
            if saved_attr is not None:
                womic_gui.app = saved_attr
        self.assertEqual(code, cli.EXIT_USAGE)
        message = err.getvalue()
        self.assertIn("python3-tk", message)
        self.assertIn("python3-tkinter", message)
        self.assertNotIn("Traceback", message)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
