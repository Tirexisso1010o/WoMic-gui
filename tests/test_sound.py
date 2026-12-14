"""Tests for PipeWire/PulseAudio integration, against realistic pactl output."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from womic_gui import sound

INFO_PIPEWIRE = """\
Server String: /run/user/1000/pulse/native
Library Protocol Version: 35
Server Protocol Version: 35
Is Local: yes
Client Index: 42
Tile Size: 65472
User Name: you
Host Name: desktop
Server Name: PulseAudio (on PipeWire 1.6.9)
Server Version: 15.0.0
Default Sample Specification: float32le 2ch 48000Hz
Default Source: alsa_input.pci-0000_00_1f.3.analog-stereo
Cookie: 1a2b:3c4d
"""

INFO_PULSEAUDIO = """\
Server String: /run/user/1000/pulse/native
Server Name: pulseaudio
Server Version: 16.1
Default Source: alsa_input.pci-0000_00_1f.3.analog-stereo
"""

SHORT_SOURCES = """\
1\talsa_output.pci-0000_00_1f.3.analog-stereo.monitor\tmodule-alsa-card.c\ts16le 2ch 48000Hz\tSUSPENDED
2\talsa_input.pci-0000_00_1f.3.analog-stereo\tmodule-alsa-card.c\ts16le 2ch 48000Hz\tSUSPENDED
7\twomic_gui\tmodule-alsa-source.c\ts16le 1ch 48000Hz\tRUNNING
"""

SHORT_MODULES = """\
0\tmodule-always-sink\t
3\tmodule-alsa-card\tdevice_id="0" name="pci-0000_00_1f.3" card_name="alsa_card.pci-0000_00_1f.3"
7\tmodule-alsa-source\tdevice=hw:CARD=Loopback,DEV=1,SUBDEV=0 source_name=womic_gui channels=1 rate=48000
"""

FULL_SOURCES = """\
Source #1
\tState: SUSPENDED
\tName: alsa_output.pci-0000_00_1f.3.analog-stereo.monitor
\tDescription: Monitor of Built-in Audio Analog Stereo
\tDriver: module-alsa-card.c

Source #7
\tState: RUNNING
\tName: womic_gui
\tDescription: WoMic-gui (phone microphone)
\tDriver: module-alsa-source.c
"""


def write_script(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class InfoParsingTests(unittest.TestCase):
    def test_parses_pipewire_server_name_and_version(self):
        name, version = sound.parse_server_info(INFO_PIPEWIRE)
        self.assertEqual(name, "PulseAudio (on PipeWire 1.6.9)")
        self.assertEqual(version, "15.0.0")

    def test_classifies_both_servers(self):
        self.assertEqual(sound.classify("PulseAudio (on PipeWire 1.6.9)"), sound.PIPEWIRE)
        self.assertEqual(sound.classify("pulseaudio"), sound.PULSEAUDIO)
        self.assertEqual(sound.classify("something else"), "")

    def test_label_uses_the_pipewire_version_not_the_pulse_protocol_one(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, version="1.6.9")
        self.assertIn("PipeWire 1.6.9", stack.label)
        self.assertIn("pulse compatibility", stack.label)


class DetectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def pactl_with(self, body: str) -> Path:
        return write_script(self.root, "pactl", body)

    def test_detects_pipewire(self):
        pactl = self.pactl_with(f"import sys\nprint({INFO_PIPEWIRE!r})\n")
        stack = sound.detect(str(pactl))
        self.assertEqual(stack.kind, sound.PIPEWIRE)
        self.assertEqual(stack.version, "1.6.9")
        self.assertTrue(stack.has_server)

    def test_detects_pulseaudio(self):
        pactl = self.pactl_with(f"import sys\nprint({INFO_PULSEAUDIO!r})\n")
        stack = sound.detect(str(pactl))
        self.assertEqual(stack.kind, sound.PULSEAUDIO)
        self.assertEqual(stack.version, "16.1")

    def test_failing_pactl_means_no_server(self):
        pactl = self.pactl_with("import sys\nprint('Connection failure: Connection refused')\nsys.exit(1)\n")
        stack = sound.detect(str(pactl))
        self.assertFalse(stack.has_server)
        self.assertIn(stack.kind, (sound.ALSA_ONLY, sound.NO_SERVER))

    def test_no_pactl_at_all(self):
        with mock.patch.object(sound, "find_tool", return_value=None):
            stack = sound.detect()
        self.assertFalse(stack.has_server)
        self.assertIsNone(stack.pactl)


class ListParsingTests(unittest.TestCase):
    def test_parses_short_sources(self):
        sources = sound.parse_short_sources(SHORT_SOURCES)
        self.assertEqual(len(sources), 3)
        self.assertEqual(sources[2].name, "womic_gui")
        self.assertEqual(sources[2].index, "7")
        self.assertEqual(sources[2].state, "RUNNING")

    def test_parses_short_modules_and_options(self):
        modules = sound.parse_short_modules(SHORT_MODULES)
        self.assertEqual([m.name for m in modules], ["module-always-sink", "module-alsa-card", "module-alsa-source"])
        self.assertEqual(modules[2].option("source_name"), "womic_gui")
        self.assertEqual(modules[2].option("device"), "hw:CARD=Loopback,DEV=1,SUBDEV=0")

    def test_parses_descriptions(self):
        descriptions = sound.parse_source_descriptions(FULL_SOURCES)
        self.assertEqual(descriptions["womic_gui"], "WoMic-gui (phone microphone)")
        self.assertIn("Monitor of", descriptions["alsa_output.pci-0000_00_1f.3.analog-stereo.monitor"])

    def test_sources_with_descriptions(self):
        calls = {"list short sources": SHORT_SOURCES, "list sources": FULL_SOURCES}

        def fake_run(argv, timeout=15.0):
            key = " ".join(argv[1:])
            return (0, calls[key]) if key in calls else (1, "nope")

        with mock.patch.object(sound, "run", side_effect=fake_run):
            sources = sound.list_sources("/usr/bin/pactl", with_descriptions=True)
        self.assertEqual(sources[2].description, "WoMic-gui (phone microphone)")


class CommandTests(unittest.TestCase):
    def test_module_args_are_what_both_servers_expect(self):
        args = sound.virtual_mic_args("hw:CARD=Loopback,DEV=1,SUBDEV=0")
        self.assertEqual(args[0], "module-alsa-source")
        self.assertIn("device=hw:CARD=Loopback,DEV=1,SUBDEV=0", args)
        self.assertIn("source_name=womic_gui", args)
        self.assertIn("source_properties=device.description=WoMic-gui", args)
        self.assertIn("channels=1", args)
        self.assertIn("rate=48000", args)
        self.assertIn("format=s16le", args)

    def test_no_argument_contains_whitespace(self):
        """pactl splits module arguments on spaces; a space breaks the parse.

        Verified against PulseAudio 17.0: 'device.description=WoMic gui' fails
        with 'Failed to parse module arguments', quoted or not.
        """
        for arg in sound.virtual_mic_args("hw:1,0", description="WoMic gui (phone)"):
            self.assertNotIn(" ", arg, arg)
        self.assertIn(
            "source_properties=device.description=WoMic-gui-(phone)",
            sound.virtual_mic_args("hw:1,0", description="WoMic gui (phone)"),
        )

    def test_empty_device_is_refused(self):
        with self.assertRaises(ValueError):
            sound.virtual_mic_args("   ")

    def test_full_command_starts_with_load_module(self):
        argv = sound.virtual_mic_command("hw:CARD=Loopback,DEV=1,SUBDEV=0", "/usr/bin/pactl")
        self.assertEqual(argv[:3], ["/usr/bin/pactl", "load-module", "module-alsa-source"])

    def test_parec_command_is_raw_pcm_on_stdout(self):
        argv = sound.parec_command("womic_gui", parec="/usr/bin/parec")
        self.assertEqual(argv[0], "/usr/bin/parec")
        self.assertIn("--device=womic_gui", argv)
        self.assertIn("--raw", argv)
        self.assertIn("--format=s16le", argv)
        # parec has no output-file option (--file= is an abbreviation of
        # --file-format and fails), so nothing here may look like one.
        self.assertFalse(any(arg.startswith("--file") for arg in argv), argv)


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_load_returns_the_module_index(self):
        pactl = write_script(self.root, "pactl", "import sys\nprint('42')\n")
        module_id, command = sound.load_virtual_mic("hw:CARD=Loopback,DEV=1,SUBDEV=0", str(pactl))
        self.assertEqual(module_id, 42)
        self.assertIn("load-module", command)
        self.assertIn("source_name=womic_gui", command)

    def test_load_failure_is_a_readable_error(self):
        pactl = write_script(
            self.root, "pactl",
            "import sys\nprint('Failure: Module initialization failed')\nsys.exit(1)\n",
        )
        with self.assertRaises(RuntimeError) as ctx:
            sound.load_virtual_mic("hw:1,0", str(pactl))
        self.assertIn("Module initialization failed", str(ctx.exception))

    def test_unexpected_output_is_reported(self):
        pactl = write_script(self.root, "pactl", "print('what?')\n")
        with self.assertRaises(RuntimeError):
            sound.load_virtual_mic("hw:1,0", str(pactl))

    def test_missing_pactl_explains_the_package(self):
        with mock.patch.object(sound, "find_tool", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                sound.load_virtual_mic("hw:1,0")
        self.assertIn("pulseaudio-utils", str(ctx.exception))

    def test_unload_and_default_source(self):
        pactl = write_script(self.root, "pactl", "import sys\nsys.exit(0)\n")
        self.assertIn("unloaded module 7", sound.unload_module(7, str(pactl)))
        self.assertIn("default input", sound.set_default_source("womic_gui", str(pactl)))

    def test_unload_failure(self):
        pactl = write_script(self.root, "pactl", "import sys\nprint('no such module')\nsys.exit(1)\n")
        with self.assertRaises(RuntimeError):
            sound.unload_module(999, str(pactl))

    def test_find_module_for_source(self):
        out = SHORT_MODULES

        def fake_run(argv, timeout=15.0):
            return (0, out)

        with mock.patch.object(sound, "run", side_effect=fake_run):
            module = sound.find_module_for_source("womic_gui", "/usr/bin/pactl")
        assert module is not None
        self.assertEqual(module.index, "7")

    def test_find_module_for_unknown_source(self):
        with mock.patch.object(sound, "run", return_value=(0, SHORT_MODULES)):
            self.assertIsNone(sound.find_module_for_source("other", "/usr/bin/pactl"))

    def test_alsa_device_for_source_reads_the_module_arguments(self):
        with mock.patch.object(sound, "run", return_value=(0, SHORT_MODULES)):
            self.assertEqual(
                sound.alsa_device_for_source("/usr/bin/pactl"),
                "hw:CARD=Loopback,DEV=1,SUBDEV=0",
            )


class SourceLookupTests(unittest.TestCase):
    def test_find_source_present_and_absent(self):
        def fake_run(argv, timeout=15.0):
            key = " ".join(argv[1:])
            if key == "list short sources":
                return 0, SHORT_SOURCES
            if key == "list sources":
                return 0, FULL_SOURCES
            return 1, ""

        with mock.patch.object(sound, "run", side_effect=fake_run):
            found = sound.find_source("womic_gui", "/usr/bin/pactl")
            missing = sound.find_source("nope", "/usr/bin/pactl")
        assert found is not None
        self.assertEqual(found.label, "WoMic-gui (phone microphone)")
        self.assertIsNone(missing)

    def test_no_pactl_means_no_sources(self):
        with mock.patch.object(sound, "find_tool", return_value=None):
            self.assertEqual(sound.list_sources(), [])
            self.assertIsNone(sound.find_source("womic_gui"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


class NativePathTests(unittest.TestCase):
    """The native path: no snd-aloop, audio redirected into the sound server."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.root / "cache")})
        env.start()
        self.addCleanup(env.stop)

    # -- plugin discovery ---------------------------------------------------
    def _plugin_tree(self, *names):
        directory = self.root / "plugins"
        directory.mkdir(exist_ok=True)
        for name in names:
            (directory / name).write_bytes(b"")
        return directory

    def test_pipewire_server_prefers_the_native_plugin(self):
        directory = self._plugin_tree(
            "libasound_module_pcm_pipewire.so", "libasound_module_pcm_pulse.so"
        )
        with mock.patch.dict(os.environ, {"ALSA_PLUGIN_DIR": str(directory)}):
            kind, path = sound.find_alsa_plugin(sound.PIPEWIRE)
        self.assertEqual(kind, "pipewire")
        self.assertEqual(path.name, "libasound_module_pcm_pipewire.so")

    def test_pulseaudio_server_never_uses_the_pipewire_plugin(self):
        # A PipeWire ALSA plugin cannot reach a PulseAudio daemon, so offering it
        # would turn a working setup into a broken one.
        directory = self._plugin_tree("libasound_module_pcm_pipewire.so")
        with mock.patch.dict(os.environ, {"ALSA_PLUGIN_DIR": str(directory)}):
            self.assertIsNone(sound.find_alsa_plugin(sound.PULSEAUDIO))

    def test_pulse_plugin_serves_a_pipewire_server(self):
        directory = self._plugin_tree("libasound_module_pcm_pulse.so")
        with mock.patch.dict(os.environ, {"ALSA_PLUGIN_DIR": str(directory)}):
            kind, _path = sound.find_alsa_plugin(sound.PIPEWIRE)
        self.assertEqual(kind, "pulse")

    # -- generated config ---------------------------------------------------
    def test_pulse_config_names_the_sink_as_a_device(self):
        text = sound.write_redirect_config("pulse").read_text()
        self.assertIn("type pulse", text)
        self.assertIn('device "womic_gui"', text)
        self.assertIn("</usr/share/alsa/alsa.conf>", text)
        self.assertIn(f"pcm.{sound.REDIRECT_PCM}", text)

    def test_pipewire_config_uses_playback_node(self):
        # Measured on pipewire 1.4.2: "node.target" is rejected with
        # "Unknown field node", playback_node is accepted and becomes
        # target.object on the stream.
        text = sound.write_redirect_config("pipewire").read_text()
        self.assertIn("type pipewire", text)
        self.assertIn('playback_node "womic_gui"', text)
        self.assertNotIn("node.target", text)

    # -- environment --------------------------------------------------------
    def test_native_env_sets_the_redirect_variables(self):
        directory = self._plugin_tree("libasound_module_pcm_pulse.so")
        with mock.patch.dict(os.environ, {"ALSA_PLUGIN_DIR": str(directory)}), \
                mock.patch.object(sound, "build_shim",
                                  return_value=self.root / "shim.so"):
            env = sound.native_env()
        self.assertEqual(env["WOMIC_ALSA_REDIRECT"], sound.REDIRECT_PCM)
        self.assertTrue(env["LD_PRELOAD"].endswith("shim.so"))
        self.assertEqual(env["ALSA_PLUGIN_DIR"], str(directory))
        self.assertTrue(Path(env["ALSA_CONFIG_PATH"]).is_file())

    def test_standard_plugin_directory_is_recognised(self):
        self.assertTrue(
            sound._STANDARD_PLUGIN_DIRS.match("/usr/lib/x86_64-linux-gnu/alsa-lib")
        )
        self.assertTrue(sound._STANDARD_PLUGIN_DIRS.match("/usr/lib64/alsa-lib"))
        self.assertFalse(
            sound._STANDARD_PLUGIN_DIRS.match("/opt/weird/usr/lib/alsa-lib")
        )

    def test_missing_plugin_is_a_clear_error(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, pactl="pactl")
        with mock.patch.object(sound, "detect", return_value=stack), \
                mock.patch.object(sound, "plugin_dirs", return_value=[]):
            with self.assertRaises(RuntimeError) as ctx:
                sound.native_env()
        self.assertIn("pipewire-alsa", str(ctx.exception))

    # -- shim build ---------------------------------------------------------
    def test_build_shim_refuses_without_a_compiler(self):
        with mock.patch.object(sound, "compiler", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                sound.build_shim()
        self.assertIn("no C compiler", str(ctx.exception))

    def test_build_shim_compiles_with_the_version_script(self):
        seen = {}

        def fake_run(argv, **_kwargs):
            seen["argv"] = argv
            Path(argv[argv.index("-o") + 1]).write_bytes(b"\x7fELF")
            return 0, ""

        with mock.patch.object(sound, "run", side_effect=fake_run):
            target = sound.build_shim(compiler_path="cc")
        self.assertTrue(target.is_file())
        self.assertIn("-shared", seen["argv"])
        self.assertIn("--version-script", " ".join(seen["argv"]))

    def test_a_built_shim_is_reused(self):
        calls = []

        def fake_run(argv, **_kwargs):
            calls.append(argv)
            Path(argv[argv.index("-o") + 1]).write_bytes(b"\x7fELF")
            return 0, ""

        with mock.patch.object(sound, "run", side_effect=fake_run):
            first = sound.build_shim(compiler_path="cc")
            second = sound.build_shim(compiler_path="cc")
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)

    # -- the null sink ------------------------------------------------------
    def test_create_sink_asks_for_48k_mono_with_a_description(self):
        pactl = write_script(self.root, "pactl", "print('12')\n")
        module_id, command = sound.create_native_sink(pactl=str(pactl))
        self.assertEqual(module_id, 12)
        self.assertIn("module-null-sink", command)
        self.assertIn("sink_name=womic_gui", command)
        self.assertIn("rate=48000", command)
        self.assertIn("channels=1", command)
        # pactl splits module arguments on spaces: no space may appear inside one
        self.assertNotIn(" (", command)

    def test_create_sink_failure_is_reported(self):
        pactl = write_script(
            self.root, "pactl", "import sys\nprint('Failure: boom')\nsys.exit(1)\n"
        )
        with self.assertRaises(RuntimeError) as ctx:
            sound.create_native_sink(pactl=str(pactl))
        self.assertIn("boom", str(ctx.exception))

    def test_sink_exists_parses_pactl(self):
        present = write_script(
            self.root, "pactl",
            "print('1\\talsa_output.x\\tmodule-null-sink.c\\ts16le 2ch 48000Hz\\tIDLE')\n"
            "print('2\\twomic_gui\\tmodule-null-sink.c\\ts16le 1ch 48000Hz\\tRUNNING')\n",
        )
        self.assertTrue(sound.sink_exists(pactl=str(present)))
        absent = write_script(self.root, "pactl2", "print('1\\tother\\tx\\ty\\tIDLE')\n")
        self.assertFalse(sound.sink_exists(pactl=str(absent)))

    def test_monitor_source_name(self):
        self.assertEqual(sound.monitor_source(), "womic_gui.monitor")
        self.assertEqual(sound.monitor_source("foo"), "foo.monitor")

    def test_find_module_for_sink(self):
        pactl = write_script(
            self.root, "pactl",
            "print('5\\tmodule-null-sink\\tsink_name=x rate=48000')\n"
            "print('6\\tmodule-null-sink\\tsink_name=womic_gui rate=48000 channels=1')\n",
        )
        module = sound.find_module_for_sink(pactl=str(pactl))
        self.assertIsNotNone(module)
        self.assertEqual(module.index, "6")

    # -- readiness ----------------------------------------------------------
    def test_ready_explains_a_missing_server(self):
        stack = sound.Stack(kind=sound.ALSA_ONLY, pactl=None)
        with mock.patch.object(sound, "detect", return_value=stack):
            ok, why = sound.native_ready()
        self.assertFalse(ok)
        self.assertIn("nothing to carry the audio", why)

    def test_ready_explains_a_missing_plugin(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, pactl="pactl")
        with mock.patch.object(sound, "detect", return_value=stack), \
                mock.patch.object(sound, "find_alsa_plugin", return_value=None):
            ok, why = sound.native_ready()
        self.assertFalse(ok)
        self.assertIn("pipewire-alsa", why)

    def test_ready_reports_the_plugin_in_use(self):
        stack = sound.Stack(kind=sound.PIPEWIRE, version="1.4.2", pactl="pactl")
        plugin = (
            "pipewire",
            Path("/usr/lib/x86_64-linux-gnu/alsa-lib/libasound_module_pcm_pipewire.so"),
        )
        with mock.patch.object(sound, "detect", return_value=stack), \
                mock.patch.object(sound, "find_alsa_plugin", return_value=plugin), \
                mock.patch.object(sound, "compiler", return_value="/usr/bin/cc"):
            ok, why = sound.native_ready()
        self.assertTrue(ok)
        self.assertIn("via pipewire", why)
