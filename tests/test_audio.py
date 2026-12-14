"""Unit tests for the ALSA helpers (no sound hardware required)."""

from __future__ import annotations

import array
import math
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from womic_gui import audio

ARECORD_LIST = """**** List of CAPTURE Hardware Devices ****
card 0: PCH [HDA Intel PCH], device 0: ALC295 Analog [ALC295 Analog]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 2: Loopback [Loopback], device 0: Loopback PCM [Loopback PCM]
  Subdevices: 2/2
  Subdevice #0: subdevice #0
  Subdevice #1: subdevice #1
card 2: Loopback [Loopback], device 1: Loopback PCM [Loopback PCM]
  Subdevices: 2/2
"""


def pcm16(samples) -> bytes:
    buf = array.array("h", samples)
    return buf.tobytes()


class ParseArecordTests(unittest.TestCase):
    def test_parses_every_card(self):
        devices = audio.parse_arecord_list(ARECORD_LIST)
        self.assertEqual(len(devices), 3)
        self.assertEqual(devices[0].card_id, "PCH")
        self.assertEqual(devices[1].card_id, "Loopback")
        self.assertEqual(devices[1].hw, "hw:2,0,0")
        self.assertEqual(devices[2].device, 1)

    def test_empty_input(self):
        self.assertEqual(audio.parse_arecord_list(""), [])
        self.assertEqual(audio.parse_arecord_list(None), [])


class DeviceChoiceTests(unittest.TestCase):
    def test_detected_devices_come_first_then_documented_default(self):
        choices = audio.device_choices(audio.parse_arecord_list(ARECORD_LIST))
        self.assertEqual(choices[0], "hw:0,0,0")
        self.assertIn(audio.DOC_DEVICE, choices)

    def test_no_labels_leak_into_device_strings(self):
        for choice in audio.device_choices(audio.parse_arecord_list(ARECORD_LIST)):
            self.assertNotIn("[", choice, "device strings are passed verbatim to arecord -D")

    def test_documented_default_is_the_first_fallback(self):
        choices = audio.device_choices([])
        self.assertEqual(choices[0], audio.DOC_DEVICE)

    def test_no_duplicates(self):
        choices = audio.device_choices(audio.parse_arecord_list(ARECORD_LIST))
        self.assertEqual(len(choices), len(set(choices)))


class RmsTests(unittest.TestCase):
    def test_silence(self):
        self.assertEqual(audio.rms_of_pcm16(pcm16([0] * 1000)), 0.0)

    def test_square_wave_is_near_full_scale(self):
        self.assertAlmostEqual(audio.rms_of_pcm16(pcm16([32767, -32768] * 500)), 1.0, places=3)

    def test_sine_wave_is_one_over_root_two(self):
        samples = [
            int(32767 * math.sin(2 * math.pi * 440 * i / 48000)) for i in range(4800)
        ]
        self.assertAlmostEqual(audio.rms_of_pcm16(pcm16(samples)), 0.7071, places=3)

    def test_odd_trailing_byte_is_ignored(self):
        self.assertEqual(audio.rms_of_pcm16(b"\x00\x00\x01"), 0.0)

    def test_empty(self):
        self.assertEqual(audio.rms_of_pcm16(b""), 0.0)

    def test_dbfs(self):
        self.assertAlmostEqual(audio.dbfs(1.0), 0.0, places=6)
        self.assertAlmostEqual(audio.dbfs(0.5), -6.02, places=2)
        self.assertEqual(audio.dbfs(0.0), -120.0)


class WavTests(unittest.TestCase):
    def test_wav_rms_and_peak(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "tone.wav"
        samples = [0, 16384, 32767, -32768, 0, 0]
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(48000)
            handle.writeframes(pcm16(samples))
        rms, peak = audio.wav_rms(path)
        self.assertGreater(rms, 0.0)
        self.assertAlmostEqual(peak, 1.0, places=3)

    def test_non_16_bit_is_rejected_clearly(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "eight.wav"
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(1)
            handle.setframerate(8000)
            handle.writeframes(b"\x80" * 100)
        with self.assertRaises(ValueError):
            audio.wav_rms(path)


class CommandTests(unittest.TestCase):
    def test_record_command_matches_the_official_recipe(self):
        command = audio.record_command("/tmp/out.wav", seconds=5)
        self.assertEqual(
            command,
            ["arecord", "-D", audio.DOC_DEVICE, "-c", "1", "-r", "48000",
             "-f", "S16_LE", "-d", "5", "-q", "/tmp/out.wav"],
        )

    def test_play_command(self):
        self.assertEqual(audio.play_command("/tmp/a.wav", binary="/usr/bin/aplay"),
                         ["/usr/bin/aplay", "-q", "/tmp/a.wav"])

    def test_record_test_without_arecord_is_a_message_not_a_crash(self):
        with mock.patch("womic_gui.discovery.find_tool", return_value=None):
            ok, message, rms = audio.record_test("/tmp/whatever.wav", seconds=1)
        self.assertFalse(ok)
        self.assertIn("arecord", message)
        self.assertEqual(rms, 0.0)


class LevelTests(unittest.TestCase):
    def test_describe_level_buckets(self):
        self.assertIn("silence", audio.describe_level(0.0))
        self.assertIn("very quiet", audio.describe_level(0.005))
        self.assertIn("quiet but present", audio.describe_level(0.03))
        self.assertIn("good level", audio.describe_level(0.3))
        self.assertIn("clipping", audio.describe_level(0.99))

    def test_spiky_garbage_is_not_reported_as_quiet_audio(self):
        """Real arecord on an uninitialised device: peak ~1.0, RMS ~0.03."""
        verdict = audio.describe_level(0.0336, peak=0.99)
        self.assertIn("spiky", verdict)
        self.assertNotIn("mic gain", verdict)

    def test_peak_does_not_mislead_real_audio(self):
        # A quiet but genuine recording has a low peak as well.
        self.assertIn("quiet but present", audio.describe_level(0.03, peak=0.1))
        self.assertIn("good level", audio.describe_level(0.3, peak=0.8))
        self.assertIn("silence", audio.describe_level(0.0, peak=0.0))

    def test_level_bar_width_is_stable(self):
        for value in (0.0, 0.5, 1.0, 2.0):
            self.assertEqual(len(audio.level_bar(value, 10)), 12)


class SourceRecordTests(unittest.TestCase):
    """record_test(source=...) captures through parec, like a real application."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bindir = self.root / "bin"
        bindir.mkdir()
        # A fake parec: writes one second of a steady signal to stdout and then
        # keeps running, exactly like the real one (it records until killed).
        (bindir / "parec").write_text(
            f"""#!{sys.executable}
import struct, sys, time
rate = next(int(a.split("=", 1)[1]) for a in sys.argv[1:] if a.startswith("--rate="))
samples = [10000] * rate
sys.stdout.buffer.write(struct.pack("<%dh" % len(samples), *samples))
sys.stdout.buffer.flush()
try:
    while True:
        time.sleep(0.05)
except KeyboardInterrupt:
    pass
""",
            encoding="utf-8",
        )
        (bindir / "parec").chmod(0o755)
        patcher = mock.patch.dict(
            os.environ, {"PATH": f"{bindir}:{os.environ.get('PATH', '')}"}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_records_and_analyses_the_source(self):
        ok, message, rms = audio.record_test(
            self.root / "sample.wav", "ignored", seconds=1, source="womic_gui"
        )
        self.assertTrue(ok, message)
        self.assertIn("womic_gui", message)
        self.assertIn("dBFS", message)
        self.assertAlmostEqual(rms, 10000 / 32768, places=3)
        # The caller asks for a WAV and must get a playable one: the raw capture
        # is an implementation detail that must not be left behind.
        wav = self.root / "sample.wav"
        self.assertTrue(wav.is_file(), "the recording should be written as a WAV")
        self.assertFalse(list(self.root.glob("*.raw")), "no leftover raw capture")
        measured, peak = audio.wav_rms(wav)
        self.assertAlmostEqual(measured, rms, places=3)
        self.assertGreater(peak, 0.0)

    def test_missing_parec_is_a_message_not_a_crash(self):
        with mock.patch("womic_gui.sound.find_tool", return_value=None):
            ok, message, rms = audio.record_test(
                self.root / "x.wav", "ignored", seconds=1, source="womic_gui"
            )
        self.assertFalse(ok)
        self.assertIn("parec", message)
        self.assertEqual(rms, 0.0)

    def test_empty_capture_is_reported(self):
        bindir = Path(os.environ["PATH"].split(os.pathsep)[0])
        (bindir / "parec").write_text(
            f"#!{sys.executable}\nimport time\nwhile True: time.sleep(0.05)\n",
            encoding="utf-8",
        )
        (bindir / "parec").chmod(0o755)
        ok, message, _rms = audio.record_test(
            self.root / "empty.wav", "ignored", seconds=1, source="womic_gui"
        )
        self.assertFalse(ok)
        self.assertIn("produced no audio", message)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
