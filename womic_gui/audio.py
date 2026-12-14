"""ALSA helpers: finding the loopback device, recording a test and measuring it.

The WO Mic client writes the phone's audio into the ``snd-aloop`` virtual sound
card.  Applications then read from that card.  This module builds the
``arecord``/``aplay`` command lines, discovers which devices exist, and
measures the loudness of a recording so the GUI can tell the user whether the
virtual microphone is actually carrying sound (silence is the usual symptom of
picking the wrong subdevice).
"""

from __future__ import annotations

import array
import math
import os
import re
import subprocess
import sys
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from . import discovery, sound

#: Device string from the official WO Mic Linux instructions.
DOC_DEVICE = "hw:CARD=Loopback,DEV=1,SUBDEV=0"

#: How long to wait for a capturing stream to deliver its first sample.
STREAM_START_TIMEOUT = 5.0

#: Fallbacks people commonly need; the loopback card is full duplex and the
#: subdevice pairing differs between kernel versions.
FALLBACK_DEVICES = (
    "hw:CARD=Loopback,DEV=0,SUBDEV=0",
    "hw:CARD=Loopback,DEV=0,SUBDEV=1",
    "hw:CARD=Loopback,DEV=1,SUBDEV=1",
    "plughw:CARD=Loopback,DEV=1,SUBDEV=0",
    "default",
)

DEVICE_RE = re.compile(
    # card 0: PCH [HDA Intel PCH], device 0: ALC295 Analog [ALC295 Analog]
    # The card id is always one token, but the device id is often several
    # ("ALC295 Analog", "Loopback PCM"), hence the non-greedy (.+?).
    r"card\s+(\d+):\s+(\S+)\s+\[([^\]]*)\],\s*device\s+(\d+):\s+(.+?)\s+\[([^\]]*)\]"
)


@dataclass(frozen=True)
class AlsaDevice:
    card: int
    card_id: str
    card_name: str
    device: int
    device_id: str
    device_name: str

    @property
    def hw(self) -> str:
        return f"hw:{self.card},{self.device},0"

    @property
    def label(self) -> str:
        return f"{self.card_id}/{self.device_name} ({self.hw})"


def parse_arecord_list(text: str | None) -> list[AlsaDevice]:
    """Parse ``arecord -l`` output into devices (tolerates None/empty)."""
    devices: list[AlsaDevice] = []
    for match in DEVICE_RE.finditer(text or ""):
        card, card_id, card_name, device, device_id, device_name = match.groups()
        devices.append(
            AlsaDevice(
                card=int(card),
                card_id=card_id,
                card_name=card_name,
                device=int(device),
                device_id=device_id,
                device_name=device_name,
            )
        )
    return devices


def list_capture_devices(arecord: str = "arecord", timeout: float = 5.0) -> list[AlsaDevice]:
    """Capture devices known to ALSA (empty list when arecord is unavailable)."""
    if not discovery.find_tool(arecord):
        return []
    code, out = discovery.run_quiet([arecord, "-l"], timeout=timeout)
    if code != 0 and not out:
        return []
    return parse_arecord_list(out)


def device_choices(devices: Iterable[AlsaDevice] | None = None) -> list[str]:
    """Device strings to offer in the GUI: detected first, then fallbacks.

    Only real ALSA device strings end up in this list - the dropdown value is
    passed verbatim to ``arecord -D``, so a human-readable label would break it.
    """
    choices: list[str] = []
    seen: set[str] = set()
    for device in devices or []:
        if device.hw not in seen:
            seen.add(device.hw)
            choices.append(device.hw)
    for candidate in (DOC_DEVICE, *FALLBACK_DEVICES):
        if candidate not in seen:
            seen.add(candidate)
            choices.append(candidate)
    return choices


def loopback_devices() -> list[str]:
    """Just the loopback-ish device strings, most likely first."""
    devices = [d for d in list_capture_devices() if "loopback" in d.card_id.lower()
               or "loopback" in d.card_name.lower()]
    return device_choices(devices)


# ------------------------------------------------------------------ commands
def record_command(
    out_path: str | os.PathLike,
    device: str = DOC_DEVICE,
    *,
    seconds: int = 8,
    rate: int = 48000,
    channels: int = 1,
    sample_format: str = "S16_LE",
    binary: str = "arecord",
) -> list[str]:
    return [
        binary,
        "-D", device,
        "-c", str(channels),
        "-r", str(rate),
        "-f", sample_format,
        "-d", str(seconds),
        "-q",
        str(out_path),
    ]


def play_command(path: str | os.PathLike, binary: str = "aplay") -> list[str]:
    return [binary, "-q", str(path)]


def unmute_command(card: str = "Loopback", binary: str = "amixer") -> list[str]:
    """Loopback capture is silent when the card is muted; unmute it defensively."""
    return [binary, "-c", card, "sset", "all", "unmute"]


# ------------------------------------------------------------------ analysis
def rms_peak_of_pcm16(data: bytes) -> tuple[float, float]:
    """Return ``(rms, peak)`` in 0..1 for raw 16-bit little-endian PCM."""
    usable = len(data) - (len(data) % 2)
    if usable <= 0:
        return 0.0, 0.0
    samples = array.array("h")
    samples.frombytes(data[:usable])
    if sys.byteorder != "little":  # pragma: no cover - exotic hosts only
        samples.byteswap()
    if not samples:
        return 0.0, 0.0
    total = sum(sample * sample for sample in samples)
    rms = math.sqrt(total / len(samples)) / 32768.0
    peak = max(abs(sample) for sample in samples) / 32768.0
    return rms, peak


def rms_of_pcm16(data: bytes) -> float:
    """Root-mean-square amplitude of 16-bit little-endian PCM, in 0.0-1.0."""
    return rms_peak_of_pcm16(data)[0]


def dbfs(rms: float) -> float:
    """Convert a linear RMS to dBFS (-inf is clamped to -120 dB)."""
    if rms <= 0:
        return -120.0
    return max(-120.0, 20.0 * math.log10(rms))


def wav_rms(path: str | os.PathLike) -> tuple[float, float]:
    """Return ``(rms, peak)`` in 0..1 for a 16-bit WAV file."""
    with wave.open(str(path), "rb") as handle:
        frames = handle.readframes(handle.getnframes())
        width = handle.getsampwidth()
    if width != 2:
        raise ValueError(f"expected 16-bit PCM, got {width * 8}-bit")
    return rms_peak_of_pcm16(frames)


def level_bar(value: float, width: int = 28) -> str:
    """A tiny ASCII meter for the log/CLI output."""
    value = min(1.0, max(0.0, value))
    filled = int(round(value * width))
    return "[" + "#" * filled + "." * (width - filled) + "]"


def describe_level(rms: float, peak: float | None = None) -> str:
    """Plain-language verdict used by the Test panel.

    ``peak`` is optional but sharpens the diagnosis a lot: an uninitialised or
    wrong device often yields *garbage* - a few samples near full scale with a
    very low average - which looks like "quiet audio" unless you also look at
    the peak.  Observed for real with ``arecord`` on a PCM that returns
    uninitialised buffers.
    """
    if peak is not None and peak > 0.9 and rms < 0.05:
        return (
            "spiky, near-silent signal - usually the wrong device or an "
            "uninitialised buffer, not speech"
        )
    if rms <= 0.0005:
        return "silence - wrong subdevice, muted card, or the phone is not streaming"
    if rms < 0.01:
        return "very quiet - probably picking up only noise"
    if rms < 0.05:
        return "quiet but present - check the phone's mic gain"
    if rms > 0.95:
        return "clipping - lower the phone's microphone volume"
    return "good level"


def record_test(
    out_path: str | os.PathLike,
    device: str = DOC_DEVICE,
    *,
    seconds: int = 3,
    rate: int = 48000,
    source: str | None = None,
) -> tuple[bool, str, float]:
    """Record a short sample and measure it.

    With ``source`` set the recording goes through the sound server (PipeWire or
    PulseAudio) using ``parec``, which is what a normal application hears; the
    ALSA device is then irrelevant.  Without it the ALSA loopback is captured
    directly with ``arecord``.

    Returns ``(ok, message, rms)``.  Never raises: a missing tool or a busy
    device is reported as a message the GUI can display verbatim.
    """
    if source:
        return _record_from_source(out_path, source, seconds=seconds, rate=rate)
    arecord = discovery.find_tool("arecord")
    if not arecord:
        return False, "arecord not found - install alsa-utils to run the audio test.", 0.0
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    command = record_command(out_path, device, seconds=seconds, rate=rate, binary=arecord)
    try:
        proc = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=seconds + 10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"arecord failed: {exc}", 0.0
    if proc.returncode != 0:
        return False, f"arecord exited {proc.returncode}: {proc.stdout.strip()}", 0.0
    try:
        rms, peak = wav_rms(out_path)
    except (OSError, ValueError, wave.Error) as exc:
        return False, f"could not analyse {out_path.name}: {exc}", 0.0
    message = (
        f"{out_path.name}: {describe_level(rms, peak)} "
        f"(RMS {rms:.4f} / {dbfs(rms):.1f} dBFS, peak {peak:.2f})"
    )
    return True, message, rms


def write_wav(
    path: str | os.PathLike,
    data: bytes,
    *,
    rate: int,
    channels: int = 1,
    sample_width: int = 2,
) -> None:
    """Wrap raw little-endian PCM in a RIFF/WAVE container."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(sample_width)
        handle.setframerate(rate)
        handle.writeframes(data)


def _record_from_source(
    out_path: str | os.PathLike,
    source: str,
    *,
    seconds: int,
    rate: int,
) -> tuple[bool, str, float]:
    """Capture from a PipeWire/PulseAudio source with ``parec``."""
    parec = sound.find_tool("parec")
    if not parec:
        return (
            False,
            "parec not found - install pulseaudio-utils (or pipewire-bin) to record "
            f"from '{source}'.",
            0.0,
        )
    out_path = Path(out_path)
    # parec writes raw PCM to stdout; capture that, then wrap it in a WAV so the
    # result can be played back like any other recording.
    raw_path = out_path.with_suffix(".raw")
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    argv = sound.parec_command(source, rate=rate, parec=parec)
    stderr = b""
    try:
        with open(raw_path, "wb") as sink:
            proc = subprocess.Popen(argv, stdout=sink, stderr=subprocess.PIPE)
            try:
                # Connecting and negotiating the stream can take a moment; time
                # the recording from the first sample, not from process start.
                startup_deadline = time.monotonic() + STREAM_START_TIMEOUT
                while time.monotonic() < startup_deadline:
                    if raw_path.stat().st_size > 0 or proc.poll() is not None:
                        break
                    time.sleep(0.05)
                if proc.poll() is None:
                    time.sleep(seconds)
                proc.terminate()  # parec records until told to stop
                try:
                    _out, stderr = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:  # pragma: no cover - stubborn
                    proc.kill()
                    _out, stderr = proc.communicate()
            except BaseException:
                proc.kill()
                raise
    except OSError as exc:
        return False, f"could not record from '{source}': {exc}", 0.0
    err_text = (stderr or b"").decode(errors="replace").strip()
    if proc.returncode not in (0, -15) and err_text:
        return False, f"parec exited {proc.returncode}: {err_text}", 0.0
    try:
        data = raw_path.read_bytes()
    except OSError as exc:
        return False, f"could not read {raw_path.name}: {exc}", 0.0
    if not data:
        raw_path.unlink(missing_ok=True)
        return (
            False,
            f"'{source}' produced no audio - is the source connected and unmuted?",
            0.0,
        )
    rms, peak = rms_peak_of_pcm16(data)
    message = (
        f"{source}: {describe_level(rms, peak)} "
        f"(RMS {rms:.4f} / {dbfs(rms):.1f} dBFS, peak {peak:.2f}, "
        f"{len(data) // (2 * rate):.0f}s)"
    )
    try:
        write_wav(out_path, data, rate=rate)
    except (OSError, wave.Error) as exc:
        return True, f"{message} (could not write {out_path.name}: {exc})", rms
    finally:
        raw_path.unlink(missing_ok=True)
    return True, message, rms
