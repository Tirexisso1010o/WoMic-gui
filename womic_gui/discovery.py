"""Locating the WO Mic client, its dependencies and the ALSA loopback card.

Nothing in here touches the network or the filesystem at import time, so the
whole module is importable (and testable) on a machine with no audio stack at
all - which is exactly the situation the GUI has to survive.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import stat
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import sound

#: Official (legacy, x86_64-only) WO Mic Linux client.
CLIENT_FILENAME = "micclient-x86_64.AppImage"
DOWNLOAD_URL = "https://wolicheng.com/womic/softwares/micclient-x86_64.AppImage"
DOCS_URL = "https://wolicheng.com/womic/wo_mic_linux.html"

#: The kernel module that provides the virtual sound card.
LOOPBACK_MODULE = "snd-aloop"
LOOPBACK_MODULE_ALT = "snd_aloop"

ELF_MAGIC = b"\x7fELF"
_DOWNLOAD_CHUNK = 256 * 1024

LEVEL_OK = "ok"
LEVEL_WARN = "warn"
LEVEL_FAIL = "fail"


@dataclass
class Check:
    """One line of the system report shown in the GUI / printed by --check."""

    name: str
    ok: bool
    detail: str = ""
    hint: str = ""
    level: str = LEVEL_OK

    def as_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "ok": self.ok,
            "level": self.level,
            "detail": self.detail,
            "hint": self.hint,
        }


# --------------------------------------------------------------------- files
def search_dirs(extra: tuple[Path, ...] = ()) -> list[Path]:
    """Directories checked for the AppImage, most likely first."""
    home = Path(os.path.expanduser("~"))
    candidates = [
        *extra,
        Path.cwd(),
        home / "Downloads",
        home / "Applications",
        home / "bin",
        home / ".local" / "bin",
        home / "opt",
        Path("/opt/womic"),
        Path("/usr/local/bin"),
    ]
    seen: list[Path] = []
    for path in candidates:
        path = Path(path).expanduser()
        if path not in seen:
            seen.append(path)
    return seen


def find_client_binary(
    explicit: str | os.PathLike | None = None,
    extra_dirs: tuple[Path, ...] = (),
) -> Path | None:
    """Best-effort search for the WO Mic AppImage.

    An explicit path wins if it exists.  Otherwise the well-known filename is
    looked for in the usual download locations, then a glob for any
    ``micclient*`` payload (older/newer names), then ``$PATH``.
    """
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None

    for directory in search_dirs(extra_dirs):
        direct = directory / CLIENT_FILENAME
        if direct.is_file():
            return direct
    for directory in search_dirs(extra_dirs):
        try:
            matches = sorted(directory.glob("micclient*"), key=lambda p: p.name)
        except OSError:
            continue
        for match in matches:
            if match.is_file():
                return match
    for name in (CLIENT_FILENAME, "micclient", "womic"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def is_appimage(path: str | os.PathLike) -> bool:
    """True when the file starts with the ELF magic (a real binary, not HTML)."""
    try:
        with open(path, "rb") as handle:
            return handle.read(4) == ELF_MAGIC
    except OSError:
        return False


def ensure_executable(path: str | os.PathLike) -> bool:
    """``chmod +x`` when needed; returns True if the file is executable now."""
    path = Path(path)
    mode = path.stat().st_mode
    if mode & stat.S_IXUSR:
        return True
    try:
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        return False
    return True


def download_client(
    dest: str | os.PathLike,
    url: str = DOWNLOAD_URL,
    *,
    progress=None,
    timeout: float = 30.0,
) -> Path:
    """Download the official AppImage to *dest*, atomically.

    ``progress`` - if given - is called as ``progress(read_bytes, total_bytes)``
    where ``total_bytes`` may be ``0`` when the server sends no Content-Length.
    The payload is verified to be an ELF binary before it replaces *dest*, so a
    captive-portal HTML error page can never masquerade as the client.
    """
    dest = Path(dest).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")

    request = urllib.request.Request(url, headers={"User-Agent": "WoMic-gui"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            total = int(response.headers.get("Content-Length") or 0)
            read = 0
            with open(part, "wb") as handle:
                while True:
                    chunk = response.read(_DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    handle.write(chunk)
                    read += len(chunk)
                    if progress:
                        progress(read, total)
        if read == 0:
            raise RuntimeError("the download was empty")
        if not is_appimage(part):
            raise RuntimeError("downloaded file is not an ELF/AppImage payload")
        os.replace(part, dest)
    except (urllib.error.URLError, OSError, RuntimeError):
        part.unlink(missing_ok=True)
        raise
    ensure_executable(dest)
    return dest


# -------------------------------------------------------------------- system
def find_tool(name: str) -> str | None:
    """Absolute path of *name* on ``$PATH``, or None."""
    return shutil.which(name)


def kernel_module_present(module: str = LOOPBACK_MODULE, release: str | None = None) -> bool:
    """True when a ``<module>.ko*`` file exists for the running kernel.

    A missing file means ``modprobe`` cannot succeed no matter what - usually
    the distributor's ``linux-modules-extra`` package is not installed.
    """
    release = release or platform.release()
    underscore = module.replace("-", "_")
    for root in (Path("/lib/modules") / release, Path("/usr/lib/modules") / release):
        if not root.is_dir():
            continue
        for pattern in (f"**/{module}.ko*", f"**/{underscore}.ko*"):
            try:
                if next(iter(root.glob(pattern)), None) is not None:
                    return True
            except OSError:
                continue
    return False


def alsa_available() -> bool:
    return Path("/proc/asound/cards").is_file()


_CARD_RE = re.compile(
    r"^\s*(\d+)\s+\[([^\]]*)\]\s*:\s*(.*?)\s+-\s+(.*?)\s*$",
)


def parse_alsa_cards(text: str) -> list[dict[str, str]]:
    """Parse ``/proc/asound/cards`` into ``[{index, id, driver, name}]``."""
    cards: list[dict[str, str]] = []
    for line in (text or "").splitlines():
        match = _CARD_RE.match(line)
        if not match:
            continue
        index, card_id, driver, name = match.groups()
        cards.append(
            {
                "index": index,
                "id": card_id.strip(),
                "driver": driver.strip(),
                "name": name.strip(),
            }
        )
    return cards


def read_alsa_cards(path: str | os.PathLike = "/proc/asound/cards") -> list[dict[str, str]]:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return parse_alsa_cards(text)


def parse_alsa_modules(text: str) -> list[tuple[str, str]]:
    """Parse ``/proc/asound/modules`` into ``[(index, module), ...]``."""
    out: list[tuple[str, str]] = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            out.append((parts[0], parts[1]))
    return out


def loopback_loaded(path: str | os.PathLike = "/proc/asound/modules") -> bool:
    """True when the ALSA loopback module is currently loaded."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(
        module in (LOOPBACK_MODULE, LOOPBACK_MODULE_ALT)
        for _, module in parse_alsa_modules(text)
    )


def loopback_card(path: str | os.PathLike = "/proc/asound/cards") -> dict[str, str] | None:
    """The ALSA card created by ``snd-aloop`` (its id is normally ``Loopback``)."""
    for card in read_alsa_cards(path):
        if card["id"].lower().startswith("loopback") or card["driver"].lower() == "loopback":
            return card
    return None


def probe_tcp(host: str, port: int, timeout: float = 1.5) -> tuple[bool, str]:
    """Try to open the WO Mic control port.

    The phone's server listens on TCP 8125 (control) and UDP 41925 (media), so a
    successful TCP connect means Wi-Fi reachability is fine and any remaining
    problem is on the audio side.
    """
    import socket

    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, f"TCP {host}:{port} reachable"
    except OSError as exc:
        return False, f"TCP {host}:{port} not reachable ({exc.__class__.__name__}: {exc})"


def run_quiet(command: list[str], timeout: float = 10.0) -> tuple[int, str]:
    """Run a helper command, never raising; returns (returncode, output)."""
    try:
        proc = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return proc.returncode, (proc.stdout or "").strip()


_VERSION_RE = re.compile(r"^v?(\d+\.\d+(?:\.\d+)?)$")


def client_version(
    binary: str | os.PathLike,
    *,
    timeout: float = 15.0,
    extract_and_run: bool = False,
) -> str | None:
    """Ask the client for its version (``micclient -v``), or return None.

    The real client prints ``WO Mic Client\\nv4.6\\n...`` even when it cannot
    start (e.g. snd-aloop missing), which makes ``-v`` a cheap identification
    probe.  AppImages on hosts without FUSE need APPIMAGE_EXTRACT_AND_RUN=1, so
    that is retried automatically.
    """
    binary = Path(binary)
    if not binary.is_file():
        return None
    attempts = (True,) if extract_and_run else (False, True)
    for extract in attempts:
        env = dict(os.environ)
        if extract:
            env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
        try:
            proc = subprocess.run(
                [str(binary), "-v"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout,
                env=env,
                cwd=str(binary.parent),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in (proc.stdout or "").splitlines():
            match = _VERSION_RE.match(line.strip())
            if match:
                return f"v{match.group(1)}"
    return None


@dataclass
class SystemReport:
    """The full pre-flight picture, assembled in dependency order."""

    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(check.level != LEVEL_FAIL for check in self.checks)

    @property
    def critical_failures(self) -> list[Check]:
        return [check for check in self.checks if check.level == LEVEL_FAIL]

    def add(self, check: Check) -> Check:
        self.checks.append(check)
        return check

    def render(self) -> str:
        icon = {LEVEL_OK: "  OK  ", LEVEL_WARN: " WARN ", LEVEL_FAIL: " FAIL "}
        lines = []
        for check in self.checks:
            lines.append(f"[{icon[check.level]}] {check.name}: {check.detail}")
            if check.hint:
                lines.append(f"          -> {check.hint}")
        return "\n".join(lines)


def system_report(client_path: str | os.PathLike | None = None) -> SystemReport:
    """Collect every environment fact the GUI needs, without touching the net."""
    report = SystemReport()

    # 1. The client binary itself.
    client = find_client_binary(client_path)
    if client is None:
        report.add(
            Check(
                "WO Mic client",
                False,
                f"{CLIENT_FILENAME} not found",
                "Use 'Download client' in the GUI, or run: "
                f"curl -L -o {CLIENT_FILENAME} {DOWNLOAD_URL}",
                LEVEL_FAIL,
            )
        )
    elif not is_appimage(client):
        report.add(
            Check(
                "WO Mic client",
                False,
                f"{client} is not an ELF/AppImage payload",
                "Re-download the client; the file looks like an error page or a stub.",
                LEVEL_FAIL,
            )
        )
    else:
        executable = ensure_executable(client)
        report.add(
            Check(
                "WO Mic client",
                executable,
                f"{client}" + ("" if executable else " (not executable and chmod failed)"),
                "" if executable else f"chmod +x {client}",
                LEVEL_OK if executable else LEVEL_FAIL,
            )
        )
        if executable:
            version = client_version(client)
            report.add(
                Check(
                    "Client version",
                    bool(version),
                    version or "unknown ('-v' printed no version)",
                    "" if version else
                    "The binary may be truncated or too old; re-download the client.",
                    LEVEL_OK if version else LEVEL_WARN,
                )
            )

    # 2. ALSA plumbing.
    # The sound server also decides whether snd-aloop is needed at all, so it is
    # detected before the ALSA section.
    stack = sound.detect()
    native_ok, native_why = sound.native_ready(stack.pactl)

    if not alsa_available():
        report.add(
            Check(
                "ALSA",
                False,
                "/proc/asound is missing - no ALSA sound stack in this environment",
                "Install/enable ALSA (or run under PipeWire's ALSA compatibility layer).",
                LEVEL_FAIL,
            )
        )
    else:
        module_here = kernel_module_present()
        if loopback_loaded():
            card = loopback_card()
            report.add(
                Check(
                    "snd-aloop module",
                    True,
                    ("loaded" + (f", card {card['index']} ({card['id']})" if card else ""))
                    + (" - not needed, the native audio path is used" if native_ok else ""),
                )
            )
            if not card:
                report.add(
                    Check(
                        "Loopback sound card",
                        False,
                        "module loaded but no Loopback card in /proc/asound/cards",
                        "Try: sudo modprobe -r snd-aloop && sudo modprobe snd-aloop",
                        LEVEL_FAIL,
                    )
                )
        elif native_ok:
            report.add(
                Check(
                    "snd-aloop module",
                    True,
                    "not loaded - not needed (native audio path)",
                    f"Client audio is redirected into the '{sound.NATIVE_SINK}' "
                    f"sink (no kernel module, no root), and "
                    f"'{sound.monitor_source()}' is the microphone.",
                    LEVEL_OK,
                )
            )
        else:
            report.add(
                Check(
                    "snd-aloop module",
                    False,
                    "not loaded" if module_here else "not loaded (and not installed)",
                    (
                        f"The client refuses to start without it ('Please first load ALSA "
                        f"snd-aloop.'). Click 'Load snd-aloop', or run: sudo modprobe "
                        f"{LOOPBACK_MODULE}"
                        if module_here
                        else f"No {LOOPBACK_MODULE}.ko* for kernel {platform.release()}: "
                        "install your distro's modules-extra package, then run: "
                        f"sudo modprobe {LOOPBACK_MODULE}"
                    )
                    + f" The native path is unavailable too: {native_why}.",
                    LEVEL_FAIL,
                )
            )
        if native_ok:
            report.add(
                Check("Native audio path", True, f"{native_why} - no kernel module needed")
            )
        user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        control = Path("/dev/snd/controlC0")
        if user and user != "root" and control.exists() and not os.access(control, os.R_OK):
            report.add(
                Check(
                    "Audio group access",
                    False,
                    f"user {user} cannot open {control}",
                    f"Add the user to the audio group: sudo usermod -aG audio {user} "
                    "(then log out and back in).",
                    LEVEL_WARN,
                )
            )

    # 3. The sound server the desktop actually uses (PipeWire / PulseAudio),
    #    which is what decides whether the loopback needs bridging.
    #    (Detected above: the snd-aloop check depends on it.)
    if stack.has_server:
        report.add(Check("Audio server", True, stack.label))
    else:
        report.add(
            Check(
                "Audio server",
                False,
                stack.label,
                "With PipeWire/PulseAudio the loopback is not visible to apps until "
                "it is bridged with module-alsa-source (the GUI's 'Create virtual "
                "mic' button). Plain ALSA works without the bridge.",
                LEVEL_WARN,
            )
        )
    report.add(
        Check(
            "pactl",
            bool(stack.pactl),
            stack.pactl or "pactl not found (pulseaudio-utils / pipewire-pulse)",
            "Needed to create and remove the virtual microphone source."
            if not stack.pactl
            else "",
            LEVEL_OK if stack.pactl else LEVEL_WARN,
        )
    )
    if stack.has_server and not stack.parec:
        report.add(
            Check(
                "parec",
                False,
                "parec not found - the audio test cannot record from the virtual source",
                "Install pulseaudio-utils (or pipewire-bin) for the recording test.",
                LEVEL_WARN,
            )
        )

    # 4. Tools the audio panel shells out to.
    for tool, why, level in (
        ("arecord", "needed to record/verify the ALSA loopback", LEVEL_WARN),
        ("aplay", "needed for the playback test button", LEVEL_WARN),
    ):
        found = find_tool(tool)
        report.add(
            Check(
                f"{tool}",
                bool(found),
                found or f"{tool} not on $PATH ({why})",
                f"Install alsa-utils to get {tool}." if not found else "",
                LEVEL_OK if found else level,
            )
        )

    # 4. Privilege helpers for modprobe.
    helpers = [name for name in ("pkexec", "sudo", "doas") if find_tool(name)]
    report.add(
        Check(
            "Privilege helper",
            bool(helpers),
            ", ".join(helpers) if helpers else "none found",
            "The GUI loads snd-aloop via pkexec/sudo; without one, run "
            f"'sudo modprobe {LOOPBACK_MODULE}' yourself.",
            LEVEL_OK if helpers else LEVEL_WARN,
        )
    )

    # 5. Capability notes that bite people in practice.
    if platform.machine() not in ("x86_64", "amd64"):
        report.add(
            Check(
                "CPU architecture",
                False,
                f"{platform.machine()}: the official client is x86_64-only",
                "On ARM there is no official Linux client; look at emulation or an "
                "alternative such as OpenMic.",
                LEVEL_FAIL,
            )
        )
    fuse = find_tool("fusermount") or find_tool("fusermount3")
    report.add(
        Check(
            "FUSE (AppImage)",
            bool(fuse),
            fuse or "fusermount not found",
            "Without FUSE the AppImage cannot self-mount: tick 'Extract & run' in the "
            "GUI (sets APPIMAGE_EXTRACT_AND_RUN=1)."
            if not fuse
            else "",
            LEVEL_OK if fuse else LEVEL_WARN,
        )
    )
    return report


def format_bytes(count: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if count < 1024 or unit == "GiB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024
    return f"{count:.1f} GiB"
