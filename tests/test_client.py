"""Tests for the client process manager, including a real start/stop round trip."""

from __future__ import annotations

import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from womic_gui import client as client_mod
from womic_gui import discovery, validation

FAKE_CLIENT = """\
#!{python}
import signal, sys, time

running = True

def handler(signum, frame):
    global running
    running = False

signal.signal(signal.SIGINT, handler)
signal.signal(signal.SIGTERM, handler)
print("WoMic fake client: " + " ".join(sys.argv[1:]), flush=True)
print("connected", flush=True)
while running:
    time.sleep(0.02)
print("disconnected", flush=True)
sys.exit(0)
"""


def make_fake_client(directory: Path) -> Path:
    path = directory / "micclient-x86_64.AppImage"
    path.write_text(FAKE_CLIENT.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class BuildCommandTests(unittest.TestCase):
    def test_wifi(self):
        self.assertEqual(
            client_mod.build_command("/tmp/client", "Wifi", "192.168.1.50"),
            ["/tmp/client", "-t", "Wifi", "192.168.1.50"],
        )

    def test_bluetooth_is_normalised(self):
        self.assertEqual(
            client_mod.build_command("/tmp/client", "bt", "AABBCCDDEEFF"),
            ["/tmp/client", "-t", "Bluetooth", "aa:bb:cc:dd:ee:ff"],
        )

    def test_default_ports_are_not_passed(self):
        """The client's own defaults (8125/41925) must not clutter the command."""
        self.assertEqual(
            client_mod.build_command(
                "/tmp/client", "Wifi", "192.168.1.50",
                service_port=8125, media_port=41925,
            ),
            ["/tmp/client", "-t", "Wifi", "192.168.1.50"],
        )

    def test_custom_ports_go_before_the_address(self):
        # Verified with `micclient -h` (v4.6): options come before the address.
        self.assertEqual(
            client_mod.build_command(
                "/tmp/client", "Wifi", "192.168.1.50",
                service_port=9000, media_port=9001,
            ),
            ["/tmp/client", "-t", "Wifi", "-s", "9000", "-m", "9001", "192.168.1.50"],
        )

    def test_out_of_range_port_is_rejected(self):
        with self.assertRaises(validation.ValidationError):
            client_mod.build_command("/tmp/client", "Wifi", "1.2.3.4", service_port=70000)

    def test_bad_target_raises_before_any_process_is_spawned(self):
        with self.assertRaises(validation.ValidationError):
            client_mod.build_command("/tmp/client", "Wifi", "not-an-ip")


class DiagnoseTests(unittest.TestCase):
    def test_snd_aloop_refusal_is_explained(self):
        diagnosis = client_mod.diagnose("Please first load ALSA snd-aloop.")
        assert diagnosis is not None
        self.assertEqual(diagnosis.level, "error")
        self.assertIn("Load snd-aloop", diagnosis.hint)

    def test_alsa_noise_is_silenced(self):
        diagnosis = client_mod.diagnose(
            "ALSA lib confmisc.c:165:(snd_config_get_card) Cannot get card index for Loopback"
        )
        assert diagnosis is not None
        self.assertEqual(diagnosis.level, "muted")
        self.assertEqual(diagnosis.hint, "")

    def test_fuse_error_points_at_extract_and_run(self):
        diagnosis = client_mod.diagnose(
            "dlopen(): error loading libfuse.so.2"
        )
        assert diagnosis is not None
        self.assertIn("Extract & run", diagnosis.hint)

    def test_connection_refused_is_a_network_hint(self):
        diagnosis = client_mod.diagnose("connect(): Connection refused")
        assert diagnosis is not None
        self.assertEqual(diagnosis.level, "warn")
        self.assertIn("Wi-Fi server", diagnosis.hint)

    def test_ordinary_output_needs_no_diagnosis(self):
        for line in ("phone disconnected", "streaming ...", ""):
            self.assertIsNone(client_mod.diagnose(line))


class ClientVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, name: str, body: str) -> Path:
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        path.chmod(0o755)
        return path

    def test_reads_the_real_clients_version_banner(self):
        # Exactly what micclient-x86_64.AppImage -v prints (plus ALSA noise).
        stub = self.write(
            "micclient-x86_64.AppImage",
            "print('ALSA lib confmisc.c:165:(snd_config_get_card) Cannot get card index')\n"
            "print('WO Mic Client')\nprint('v4.6')\nprint('http://www.wolicheng.com/womic/')\n",
        )
        self.assertEqual(discovery.client_version(stub), "v4.6")

    def test_no_version_means_none(self):
        stub = self.write("junk", "print('nothing useful here')\n")
        self.assertIsNone(discovery.client_version(stub))

    def test_missing_binary_is_none(self):
        self.assertIsNone(discovery.client_version(self.root / "absent"))


class WoMicClientLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.binary = make_fake_client(Path(self.tmp.name))
        self.lines: list[str] = []
        self.exited: list[int | None] = []
        self.got_output = threading.Event()

    def make(self, **kwargs) -> client_mod.WoMicClient:
        def on_output(line: str) -> None:
            self.lines.append(line)
            self.got_output.set()

        return client_mod.WoMicClient(
            self.binary,
            "Wifi",
            "192.168.1.50",
            on_output=on_output,
            on_exit=self.exited.append,
            **kwargs,
        )

    def test_start_streams_output_then_stops_on_sigint(self):
        instance = self.make()
        self.assertFalse(instance.is_running)
        pid = instance.start()
        self.assertGreater(pid, 0)
        self.assertTrue(self.got_output.wait(10), "no output captured from the client")
        self.assertIn("WoMic fake client: -t Wifi 192.168.1.50", "\n".join(self.lines))
        self.assertTrue(instance.is_running)

        note = instance.stop(log=self.lines.append)
        self.assertIn("SIGINT", note)
        self.assertFalse(instance.is_running)
        self.assertEqual(instance.returncode, 0)
        self.assertTrue(self.got_output.wait(2))

    def test_stop_without_start_is_harmless(self):
        self.assertIn("no client", self.make().stop())

    def test_second_client_from_same_instance_is_refused(self):
        instance = self.make()
        instance.start()
        self.addCleanup(instance.stop)
        with self.assertRaises(client_mod.ClientError):
            instance.start()

    def test_missing_binary_raises_client_error(self):
        instance = client_mod.WoMicClient(self.binary.with_name("nope"), "Wifi", "1.2.3.4")
        with self.assertRaises(client_mod.ClientError) as ctx:
            instance.start()
        self.assertIn("not found", str(ctx.exception))

    def test_non_executable_binary_is_reported(self):
        instance = client_mod.WoMicClient(self.binary, "Wifi", "1.2.3.4")
        # A read-only mount or sticky directory can make chmod fail; simulate it.
        with mock.patch("womic_gui.discovery.ensure_executable", return_value=False):
            with self.assertRaises(client_mod.ClientError) as ctx:
                instance.start()
        self.assertIn("executable", str(ctx.exception))
        self.assertFalse(instance.is_running)

    def test_command_line_is_shell_quoted(self):
        instance = self.make()
        self.assertIn("-t Wifi 192.168.1.50", instance.command_line())

    def test_extract_and_run_sets_env(self):
        wrapper = Path(self.tmp.name) / "envcheck"
        wrapper.write_text(
            "#!{}\nimport os,sys\nprint('AEAR=' + os.environ.get('APPIMAGE_EXTRACT_AND_RUN','unset'), flush=True)\n".format(
                sys.executable
            ),
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        seen: list[str] = []
        done = threading.Event()

        def on_output(line: str) -> None:
            seen.append(line)
            done.set()

        instance = client_mod.WoMicClient(
            wrapper, "Wifi", "1.2.3.4", on_output=on_output, extract_and_run=True
        )
        instance.start()
        self.assertTrue(done.wait(10))
        instance.wait(5)
        self.assertIn("AEAR=1", "\n".join(seen))


class ProcScanTests(unittest.TestCase):
    def make_proc(self, entries: dict[int, list[str]], parents: dict[int, int] | None = None) -> Path:
        root = Path(tempfile.mkdtemp(dir=self.tmp.name))
        parents = parents or {}
        for pid, argv in entries.items():
            path = root / str(pid)
            path.mkdir()
            (path / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
            (path / "stat").write_text(f"{pid} (proc {pid}) S {parents.get(pid, 1)} 0 0\n")
        return root

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_finds_client_processes_only(self):
        root = self.make_proc(
            {
                101: ["/home/u/Downloads/micclient-x86_64.AppImage", "-t", "Wifi", "10.0.0.5"],
                102: ["/usr/bin/firefox"],
                103: ["python3", "-m", "womic_gui"],
                104: ["bash", "/home/u/bin/womic-gui"],
            }
        )
        found = client_mod.find_running_clients(root, skip_pid=999)
        self.assertEqual([entry.pid for entry in found], [101])
        self.assertIn("micclient", found[0].command)

    def test_shell_wrapper_is_not_mistaken_for_the_client(self):
        """A shell whose command *string* mentions the client must not match.

        This was a real bug: the GUI matched its own shell, then sent SIGINT to
        the whole process group - killing itself mid-run.
        """
        root = self.make_proc(
            {
                201: [
                    "/bin/sh",
                    "-c",
                    "cd repo && python3 scripts/gui_smoke.py "
                    "--real-client /home/u/Downloads/micclient-x86_64.AppImage",
                ],
                202: ["python3", "scripts/gui_smoke.py"],
            }
        )
        self.assertEqual(client_mod.find_running_clients(root, skip_pid=999), [])

    def test_own_process_tree_is_never_matched(self):
        root = self.make_proc(
            {
                100: ["/home/u/micclient-x86_64.AppImage", "-t", "Wifi", "1.2.3.4"],
                200: ["python3", "-m", "womic_gui"],
                300: ["/opt/micclient-x86_64.AppImage", "-t", "Bluetooth", "aa:bb"],
            },
            parents={200: 100},
        )
        found = client_mod.find_running_clients(root, skip_pid=200)
        self.assertEqual([entry.pid for entry in found], [300])

    def test_missing_proc_root_is_not_an_error(self):
        self.assertEqual(client_mod.find_running_clients(self.tmp.name + "/absent"), [])

    def test_terminate_pids_reports_missing_process(self):
        notes = client_mod.terminate_pids([999_999], grace=0)
        self.assertIn("already gone", notes[0])

    def test_terminate_pids_signals_a_real_process(self):
        # A child that installs its own SIGINT handler proves delivery without
        # depending on the inherited disposition (a shell may start us with
        # SIGINT ignored, which would make a bare sleep() ignore the signal).
        script = (
            "import signal, sys, time\n"
            "signal.signal(signal.SIGINT, lambda *a: sys.exit(0))\n"
            "print('ready', flush=True)\n"
            "time.sleep(30)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            with proc.stdout:
                self.assertEqual(proc.stdout.readline().strip(), "ready")
            notes = client_mod.terminate_pids([proc.pid], grace=0.5)
            self.assertIn("SIGINT", notes[0])
            self.assertEqual(proc.wait(timeout=10), 0, "the child ignored SIGINT")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


class PreflightTests(unittest.TestCase):
    def test_reports_missing_module_and_binary(self):
        instance = client_mod.WoMicClient(Path("/nonexistent/micclient"), "Wifi", "1.2.3.4")
        notes = instance.preflight()
        self.assertTrue(any("not found" in note for note in notes))

    def test_snd_aloop_note_matches_reality(self):
        """The real client exits immediately instead of streaming: say so."""
        instance = client_mod.WoMicClient(Path("/nonexistent/micclient"), "Wifi", "1.2.3.4")
        with mock.patch("womic_gui.discovery.loopback_loaded", return_value=False):
            notes = instance.preflight()
        joined = " ".join(notes)
        self.assertIn("exits immediately", joined)
        self.assertIn("snd-aloop", joined)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
