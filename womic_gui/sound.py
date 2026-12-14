"""PulseAudio and PipeWire integration.

The WO Mic client only writes into the ALSA ``snd-aloop`` card.  Applications
on a modern desktop do not talk to ALSA: they ask *PipeWire* or *PulseAudio* for
a source, and the raw loopback PCM is not in that list.  The bridge is the
``module-alsa-source`` module, which both sound servers implement with the same
options (pipewire-pulse ships it as a built-in module too), so one code path
serves both::

    pactl load-module module-alsa-source device=hw:CARD=Loopback,DEV=1,SUBDEV=0 \
        source_name=womic_gui \
        source_properties=device.description=WoMic-gui (phone microphone) \
        channels=1 rate=48000 format=s16le

The result is an ordinary microphone: Discord/Zoom/OBS/Chrome just see
"WoMic-gui (phone microphone)".

This module is a leaf: it imports nothing from the rest of the package (which is
what keeps ``audio`` -> ``sound`` and ``discovery`` -> ``sound`` acyclic).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import APP_ID

PIPEWIRE = "pipewire"
PULSEAUDIO = "pulseaudio"
ALSA_ONLY = "alsa"
NO_SERVER = "none"

#: PulseAudio identifiers allow a-z A-Z 0-9 . _
SOURCE_NAME = "womic_gui"

#: Shown in application microphone lists.  It must NOT contain spaces: pactl
#: module arguments are space separated and the value has no quoting syntax, so
#: "WoMic-gui (phone microphone)" makes module-alsa-source fail to parse its
#: arguments (verified against PulseAudio 17.0 - both unquoted and quoted fail).
SOURCE_DESCRIPTION = "WoMic-gui"

DEFAULT_CHANNELS = 1
DEFAULT_RATE = 48000
DEFAULT_FORMAT = "s16le"

#: `pactl list short sources` columns: index name driver spec state
_SHORT_SOURCE_RE = re.compile(r"^(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$")
_SHORT_MODULE_RE = re.compile(r"^(\d+)\s+(\S+)\s*(.*)$")

#: pipewire-pulse reports itself as "PulseAudio (on PipeWire 1.6.9)".
_PIPEWIRE_VERSION_RE = re.compile(r"on PipeWire\s+([0-9][0-9A-Za-z.~+-]*)")


@dataclass(frozen=True)
class Source:
    """One entry from ``pactl list short sources``."""

    index: str
    name: str
    driver: str
    spec: str
    state: str
    description: str = ""

    @property
    def label(self) -> str:
        return self.description or self.name


@dataclass(frozen=True)
class Module:
    """One entry from ``pactl list short modules``."""

    index: str
    name: str
    arguments: str

    def option(self, key: str) -> str:
        match = re.search(rf"(?:^|\s){re.escape(key)}=(\S+)", self.arguments)
        return match.group(1) if match else ""


@dataclass(frozen=True)
class Stack:
    """The sound server this desktop is actually running."""

    kind: str
    name: str = ""
    version: str = ""
    pactl: str | None = None
    parec: str | None = None

    @property
    def has_server(self) -> bool:
        return self.kind in (PIPEWIRE, PULSEAUDIO)

    @property
    def label(self) -> str:
        if self.kind == PIPEWIRE:
            return f"PipeWire {self.version}".strip() + " (pulse compatibility)"
        if self.kind == PULSEAUDIO:
            return f"PulseAudio {self.version}".strip()
        if self.kind == ALSA_ONLY:
            return "plain ALSA - no PipeWire/PulseAudio server"
        return "no sound server detected"


def find_tool(name: str) -> str | None:
    return shutil.which(name)


def run(argv: list[str], timeout: float = 15.0) -> tuple[int, str]:
    """Run a helper command, never raising; returns (returncode, output)."""
    try:
        proc = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return proc.returncode, (proc.stdout or "").strip()


# ------------------------------------------------------------------- parsing
def parse_server_info(text: str) -> tuple[str, str]:
    """Parse ``pactl info`` into ``(server name, server version)``."""
    name = version = ""
    for line in (text or "").splitlines():
        key, _, value = line.partition(":")
        key = key.strip().lower()
        if key == "server name":
            name = value.strip()
        elif key == "server version":
            version = value.strip()
    return name, version


def classify(name: str) -> str:
    """Map a ``pactl info`` server name to a stack kind."""
    lowered = (name or "").lower()
    if "pipewire" in lowered:
        return PIPEWIRE
    if "pulseaudio" in lowered:
        return PULSEAUDIO
    return ""


def detect(pactl: str | None = None) -> Stack:
    """Work out which sound server is running and which tools are available."""
    pactl_path = pactl or find_tool("pactl")
    parec_path = find_tool("parec")
    if pactl_path:
        code, out = run([pactl_path, "info"])
        if code == 0:
            name, version = parse_server_info(out)
            kind = classify(name)
            if kind:
                if kind == PIPEWIRE:
                    # "PulseAudio (on PipeWire 1.6.9)" - the pulse protocol
                    # version is useless to the user, the PipeWire one is not.
                    match = _PIPEWIRE_VERSION_RE.search(name)
                    if match:
                        version = match.group(1)
                return Stack(kind=kind, name=name, version=version,
                             pactl=pactl_path, parec=parec_path)
    # No usable server: still tell the user whether plain ALSA exists.
    import os

    alsa = os.path.isdir("/proc/asound")
    return Stack(kind=ALSA_ONLY if alsa else NO_SERVER, pactl=pactl_path, parec=parec_path)


def parse_short_sources(text: str) -> list[Source]:
    """Parse ``pactl list short sources``.

    The real output is tab separated, and the sample specification column
    contains spaces (``s16le 2ch 48000Hz``), so splitting on whitespace is
    wrong - split on tabs, with a best-effort fallback for pasted output.
    """
    sources: list[Source] = []
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if "\t" in line:
            parts = [part.strip() for part in line.split("\t")]
        elif "  " in line:
            parts = [part.strip() for part in re.split(r"\s{2,}", line.strip())]
        else:
            parts = line.split(None, 4)
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        index, name, driver, spec, state = parts[:5]
        sources.append(Source(index, name, driver, spec, state))
    return sources


def parse_short_modules(text: str) -> list[Module]:
    modules: list[Module] = []
    for line in (text or "").splitlines():
        match = _SHORT_MODULE_RE.match(line.strip())
        if match:
            index, name, arguments = match.groups()
            modules.append(Module(index, name, arguments.strip()))
    return modules


def parse_source_descriptions(text: str) -> dict[str, str]:
    """Map source name -> ``Description:`` from a full ``pactl list sources``."""
    descriptions: dict[str, str] = {}
    current = ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("Name:"):
            current = line.split(":", 1)[1].strip()
        elif line.startswith("Description:") and current:
            descriptions[current] = line.split(":", 1)[1].strip()
            current = ""
    return descriptions


# ------------------------------------------------------------------- queries
def list_sources(pactl: str | None = None, *, with_descriptions: bool = False) -> list[Source]:
    """Sources the sound server knows about (empty on failure)."""
    pactl_path = pactl or find_tool("pactl")
    if not pactl_path:
        return []
    code, out = run([pactl_path, "list", "short", "sources"])
    if code != 0:
        return []
    sources = parse_short_sources(out)
    if with_descriptions and sources:
        code, full = run([pactl_path, "list", "sources"])
        if code == 0:
            descriptions = parse_source_descriptions(full)
            sources = [
                Source(s.index, s.name, s.driver, s.spec, s.state,
                       descriptions.get(s.name, ""))
                for s in sources
            ]
    return sources


def find_source(name: str = SOURCE_NAME, pactl: str | None = None) -> Source | None:
    for source in list_sources(pactl, with_descriptions=True):
        if source.name == name:
            return source
    return None


def find_module_for_source(name: str = SOURCE_NAME, pactl: str | None = None) -> Module | None:
    """The module that created a source, so it can be unloaded after a restart."""
    pactl_path = pactl or find_tool("pactl")
    if not pactl_path:
        return None
    code, out = run([pactl_path, "list", "short", "modules"])
    if code != 0:
        return None
    for module in parse_short_modules(out):
        if module.name != "module-alsa-source":
            continue
        if module.option("source_name") == name or f"source_name={name}" in module.arguments:
            return module
    return None


# ------------------------------------------------------------------ commands
def virtual_mic_args(
    device: str,
    *,
    name: str = SOURCE_NAME,
    description: str = SOURCE_DESCRIPTION,
    channels: int = DEFAULT_CHANNELS,
    rate: int = DEFAULT_RATE,
    fmt: str = DEFAULT_FORMAT,
) -> list[str]:
    """The ``module-alsa-source`` arguments that describe our virtual mic.

    Every value must be free of whitespace - see the note on
    :data:`SOURCE_DESCRIPTION`.
    """
    device = str(device).strip()
    description = str(description).strip()
    if not device:
        raise ValueError("an ALSA device is required")
    if not description or any(char.isspace() for char in description):
        description = "".join(
            "-" if char.isspace() else char for char in (description or SOURCE_DESCRIPTION)
        )
    return [
        "module-alsa-source",
        f"device={device}",
        f"source_name={name}",
        f"source_properties=device.description={description}",
        f"channels={int(channels)}",
        f"rate={int(rate)}",
        f"format={fmt}",
    ]


def virtual_mic_command(device: str, pactl: str = "pactl", **kwargs) -> list[str]:
    """Full argv that creates the virtual microphone."""
    return [pactl, "load-module", *virtual_mic_args(device, **kwargs)]


def load_virtual_mic(
    device: str,
    pactl: str | None = None,
    **kwargs,
) -> tuple[int, str]:
    """Create the virtual source; returns ``(module_index, command_line)``."""
    pactl_path = pactl or find_tool("pactl")
    if not pactl_path:
        raise RuntimeError(
            "pactl is not installed - install pulseaudio-utils (PulseAudio) or "
            "pipewire-pulse (PipeWire) to expose the loopback as a microphone."
        )
    argv = virtual_mic_command(device, pactl_path, **kwargs)
    code, out = run(argv, timeout=20.0)
    if code != 0:
        raise RuntimeError(f"pactl load-module failed ({code}): {out}")
    match = re.match(r"^\s*(\d+)\s*$", out)
    if not match:
        raise RuntimeError(f"unexpected pactl output: {out!r}")
    import shlex

    return int(match.group(1)), " ".join(shlex.quote(part) for part in argv)


def unload_module(index: int | str, pactl: str | None = None) -> str:
    """Remove a module by index; returns a human-readable note."""
    pactl_path = pactl or find_tool("pactl")
    if not pactl_path:
        raise RuntimeError("pactl is not installed")
    code, out = run([pactl_path, "unload-module", str(index)])
    if code != 0:
        raise RuntimeError(f"pactl unload-module {index} failed ({code}): {out}")
    return f"unloaded module {index}"


def set_default_source(name: str = SOURCE_NAME, pactl: str | None = None) -> str:
    pactl_path = pactl or find_tool("pactl")
    if not pactl_path:
        raise RuntimeError("pactl is not installed")
    code, out = run([pactl_path, "set-default-source", name])
    if code != 0:
        raise RuntimeError(f"pactl set-default-source {name} failed ({code}): {out}")
    return f"{name} is now the default input"


def parec_command(
    source: str,
    *,
    rate: int = DEFAULT_RATE,
    channels: int = DEFAULT_CHANNELS,
    fmt: str = DEFAULT_FORMAT,
    parec: str = "parec",
) -> list[str]:
    """Raw capture from a PulseAudio/PipeWire source, written to **stdout**.

    ``parec`` has no output-file option (``--file=`` would be read as an
    abbreviation of ``--file-format``, which fails with "Unknown file format"),
    so the caller redirects stdout.  ``--raw`` gives header-less PCM.
    """
    return [
        parec,
        f"--device={source}",
        f"--rate={rate}",
        f"--channels={channels}",
        f"--format={fmt}",
        "--raw",
    ]


#: Options to append to the ALSA loopback device when we know what works.
def alsa_device_for_source(pactl: str | None = None) -> str | None:
    """The ALSA device behind our virtual source, as reported by the server."""
    module = find_module_for_source(SOURCE_NAME, pactl)
    if module:
        return module.option("device") or None
    return None


# ====================================================================== native
# Mode without the snd-aloop kernel module.
#
# The closed client opens "hw:CARD=Loopback,..." and refuses to run when that
# fails, and alsa-lib cannot redirect the name through configuration (the
# arguments become config fields that every PCM plugin rejects with "Unknown
# field card" - verified).  What does work is interposing snd_pcm_open() with a
# tiny LD_PRELOAD shim and pointing the redirected name at PipeWire's or
# PulseAudio's ALSA plugin, feeding a null sink whose monitor is the microphone:
#
#   client -> [shim] -> womic_gui_redirect -> pipewire/pulse plugin
#          -> null sink "womic_gui" -> "womic_gui.monitor" = virtual microphone

#: The null sink; its monitor is what applications use as the microphone.
NATIVE_SINK = SOURCE_NAME
#: ALSA PCM alias the shim redirects the client's loopback names to.
REDIRECT_PCM = "womic_gui_redirect"
SINK_RATE = 48000
SINK_CHANNELS = 1

_PLUGIN_FILES = (
    ("pipewire", "libasound_module_pcm_pipewire.so"),
    ("pulse", "libasound_module_pcm_pulse.so"),
)
_STANDARD_PLUGIN_DIRS = re.compile(r"^/usr/lib(64|/[\w-]+)?/alsa-lib$")


def cache_dir() -> Path:
    """Where the built shim and the generated ALSA config live."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    return Path(base) / APP_ID


def plugin_dirs() -> list[Path]:
    dirs: list[Path] = []
    override = os.environ.get("ALSA_PLUGIN_DIR")
    if override:
        dirs.append(Path(override))
    for base in (
        "/usr/lib/x86_64-linux-gnu",
        "/usr/lib/aarch64-linux-gnu",
        "/usr/lib/arm-linux-gnueabihf",
        "/usr/lib/i386-linux-gnu",
        "/usr/lib64",
        "/usr/lib",
    ):
        dirs.append(Path(base) / "alsa-lib")
    return dirs


def find_alsa_plugin(stack_kind: str | None = None) -> tuple[str, Path] | None:
    """The ALSA plugin that can reach the running server: (kind, path) or None.

    ``pipewire-alsa`` ships libasound_module_pcm_pipewire.so, ``libasound2-plugins``
    (PulseAudio) ships the pulse one.  A PipeWire server accepts both the native
    plugin and the pulse one (pipewire-pulse answers that); a PulseAudio server
    only understands the pulse plugin, so the native one is never offered there.
    """
    if stack_kind is None:
        stack_kind = detect().kind
    wanted = _PLUGIN_FILES
    if stack_kind == PULSEAUDIO:
        wanted = tuple(entry for entry in _PLUGIN_FILES if entry[0] == "pulse")
    for kind, filename in wanted:
        for directory in plugin_dirs():
            candidate = directory / filename
            if candidate.is_file():
                return kind, candidate
    return None


def shim_source() -> Path:
    return Path(__file__).resolve().parent / "alsa_redirect.c"


def shim_map() -> Path:
    return Path(__file__).resolve().parent / "alsa_redirect.map"


def shim_path() -> Path:
    return cache_dir() / "libwomic_redirect.so"


def compiler() -> str | None:
    for name in ("cc", "gcc", "clang", "tcc"):
        found = find_tool(name)
        if found:
            return found
    return None


def build_shim(force: bool = False, compiler_path: str | None = None) -> Path:
    """Compile the LD_PRELOAD redirect shim once, then reuse it.

    Raises :class:`RuntimeError` with a fixable message when no compiler exists.
    """
    target = shim_path()
    source, mapfile = shim_source(), shim_map()
    if not source.is_file() or not mapfile.is_file():
        raise RuntimeError(
            f"redirection sources are missing ({source.name}/{mapfile.name}) - "
            "the package data was not installed"
        )
    newest = max(source.stat().st_mtime, mapfile.stat().st_mtime)
    if not force and target.is_file() and target.stat().st_mtime >= newest:
        return target

    cc = compiler_path or compiler()
    if cc is None:
        raise RuntimeError(
            "no C compiler is available to build the ALSA redirection shim "
            "(needed to run without snd-aloop). Install gcc/clang, or load "
            "snd-aloop instead."
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        cc, "-shared", "-fPIC", "-O2", "-o", str(target), str(source),
        "-ldl", f"-Wl,--version-script={mapfile}",
    ]
    code, out = run(argv, timeout=180)
    if code != 0 or not target.is_file():
        raise RuntimeError(f"{Path(cc).name} failed: {(out or 'no output').strip()[:400]}")
    return target


def write_redirect_config(
    plugin: str,
    sink: str = NATIVE_SINK,
    path: str | os.PathLike | None = None,
) -> Path:
    """Write the ALSA config that names our redirect PCM (for the client's env)."""
    target = Path(path) if path else cache_dir() / "alsa.conf"
    if plugin == "pipewire":
        # pipewire-alsa names the target node with playback_node/capture_node
        # (it rejects "node.target": measured on 1.4.2).
        destination = f'playback_node "{sink}"'
    else:
        destination = f'device "{sink}"'
    content = (
        "# Generated by WoMic-gui: the client's loopback names are redirected\n"
        "# here by libwomic_redirect.so, so PipeWire/PulseAudio can carry the audio.\n"
        "</usr/share/alsa/alsa.conf>\n"
        f"pcm.{REDIRECT_PCM} {{\n"
        "    type plug\n"
        "    slave.pcm {\n"
        f"        type {plugin}\n"
        f"        {destination}\n"
        "    }\n"
        "}\n"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def native_ready(pactl: str | None = None) -> tuple[bool, str]:
    """Can the client run without snd-aloop? Returns ``(ok, reason)``."""
    stack = detect(pactl)
    if not stack.has_server:
        return False, (
            "no PipeWire/PulseAudio server is running, so there is nothing to "
            "carry the audio without snd-aloop"
        )
    plugin = find_alsa_plugin(stack.kind)
    if plugin is None:
        return False, (
            "no ALSA plugin for PipeWire/PulseAudio - install pipewire-alsa "
            "(PipeWire) or libasound2-plugins (PulseAudio)"
        )
    if not shim_path().is_file() and compiler() is None:
        return False, (
            "the redirection shim is not built and no C compiler is installed "
            "(install gcc, or load snd-aloop instead)"
        )
    return True, f"{stack.label} via {plugin[0]}"


def native_env(
    sink: str = NATIVE_SINK,
    plugin: tuple[str, Path] | None = None,
    stack_kind: str | None = None,
) -> dict[str, str]:
    """Environment that makes the client write into the sound server.

    Raises RuntimeError when the pieces cannot be prepared.
    """
    found = plugin or find_alsa_plugin(stack_kind)
    if found is None:
        raise RuntimeError(
            "no ALSA plugin for PipeWire/PulseAudio found - install pipewire-alsa "
            "or libasound2-plugins"
        )
    kind, plugin_path = found
    env = {
        "LD_PRELOAD": str(build_shim()),
        "ALSA_CONFIG_PATH": str(write_redirect_config(kind, sink)),
        "WOMIC_ALSA_REDIRECT": REDIRECT_PCM,
    }
    directory = str(plugin_path.parent)
    if not _STANDARD_PLUGIN_DIRS.match(directory):
        env["ALSA_PLUGIN_DIR"] = directory
    return env


def sink_exists(sink: str = NATIVE_SINK, pactl: str | None = None) -> bool:
    pactl_path = pactl or find_tool("pactl")
    if not pactl_path:
        return False
    code, out = run([pactl_path, "list", "short", "sinks"])
    if code != 0:
        return False
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) > 1 and parts[1] == sink:
            return True
    return False


def create_native_sink(
    sink: str = NATIVE_SINK,
    *,
    description: str = SOURCE_DESCRIPTION,
    rate: int = SINK_RATE,
    channels: int = SINK_CHANNELS,
    pactl: str | None = None,
) -> tuple[int, str]:
    """Create the null sink the client's audio lands in; returns (module, cmd)."""
    pactl_path = pactl or find_tool("pactl")
    if not pactl_path:
        raise RuntimeError("pactl is not installed")
    argv = [
        pactl_path, "load-module", "module-null-sink",
        f"sink_name={sink}",
        f"rate={int(rate)}",
        f"channels={int(channels)}",
        f"sink_properties=device.description={description}",
    ]
    code, out = run(argv, timeout=20.0)
    if code != 0:
        raise RuntimeError(f"pactl load-module module-null-sink failed ({code}): {out}")
    match = re.match(r"^\s*(\d+)\s*$", out)
    if not match:
        raise RuntimeError(f"unexpected pactl output: {out!r}")
    import shlex

    return int(match.group(1)), " ".join(shlex.quote(part) for part in argv)


def find_module_for_sink(sink: str = NATIVE_SINK, pactl: str | None = None) -> Module | None:
    pactl_path = pactl or find_tool("pactl")
    if not pactl_path:
        return None
    code, out = run([pactl_path, "list", "short", "modules"])
    if code != 0:
        return None
    for module in parse_short_modules(out):
        if module.name != "module-null-sink":
            continue
        if module.option("sink_name") == sink:
            return module
    return None


def monitor_source(sink: str = NATIVE_SINK) -> str:
    """The source name that mirrors what is played into *sink*."""
    return f"{sink}.monitor"


def native_source(sink: str = NATIVE_SINK, pactl: str | None = None) -> Source | None:
    """The monitor of the null sink - the microphone applications will pick."""
    if not sink_exists(sink, pactl):
        return None
    return find_source(monitor_source(sink), pactl)
