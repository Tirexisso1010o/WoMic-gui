"""Running and stopping the WO Mic client as a managed subprocess.

The client is a long-lived foreground process that prints its progress to the
terminal.  This module turns it into something a GUI can drive: start with
validated arguments, stream its output line by line to a callback, and stop it
politely (SIGINT, exactly like the community ``womic.sh`` script) with SIGTERM
and SIGKILL as escalation.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from . import discovery, validation

#: Milliseconds the client is given to disconnect on SIGINT before SIGTERM.
SIGINT_GRACE = 5.0
SIGTERM_GRACE = 3.0

#: Substrings that identify our own process tree, never the WO Mic client.
APP_MARKERS = ("womic_gui", "womic-gui", "gui_smoke")

#: Documented defaults of the official client (-s / -m).
DEFAULT_SERVICE_PORT = 8125
DEFAULT_MEDIA_PORT = 41925

OutputCallback = Callable[[str], None]
ExitCallback = Callable[[int | None], None]


class ClientError(RuntimeError):
    """A problem the user can act on (missing binary, bad target, busy port)."""


@dataclass(frozen=True)
class Diagnosis:
    """An explanation for a line the client printed."""

    hint: str
    level: str = "warn"  # "warn" | "error" | "muted"


#: Lines the real client (v4.6) prints, and what the user should do about them.
#: Verified against micclient-x86_64.AppImage, not guessed.
_DIAGNOSES: tuple[tuple[str, Diagnosis], ...] = (
    (
        "please first load alsa snd-aloop",
        Diagnosis(
            "The client refuses to start without the loopback card. Click "
            "'Load snd-aloop' (or run: sudo modprobe snd-aloop) and connect again.",
            "error",
        ),
    ),
    (
        "cannot get card index for loopback",
        Diagnosis("", "muted"),  # alsa-lib noise that precedes the real error
    ),
    (
        "libfuse.so",
        Diagnosis(
            "The AppImage cannot self-mount: tick 'Extract & run' or install "
            "libfuse2.",
            "error",
        ),
    ),
    (
        "invalid transport type",
        Diagnosis(
            "The client rejected the transport - the command line is malformed. "
            "This is a bug in WoMic-gui, please report it.",
            "error",
        ),
    ),
    (
        "invalid option",
        Diagnosis(
            "The client rejected an option - the command line is malformed. "
            "This is a bug in WoMic-gui, please report it.",
            "error",
        ),
    ),
    (
        "connection refused",
        Diagnosis(
            "The phone refused the connection: start the Wi-Fi server in the WO Mic "
            "app and check that both devices are on the same network.",
            "warn",
        ),
    ),
    (
        "device or resource busy",
        Diagnosis(
            "The loopback device is busy: another client is probably still running.",
            "warn",
        ),
    ),
)


def diagnose(line: str) -> Diagnosis | None:
    """Map a client output line to an explanation, or None if it needs none."""
    lowered = (line or "").lower()
    for pattern, diagnosis in _DIAGNOSES:
        if pattern in lowered:
            return diagnosis
    return None


def build_command(
    binary: str | os.PathLike,
    transport: str,
    target: str,
    *,
    service_port: int | None = None,
    media_port: int | None = None,
) -> list[str]:
    """Build the client command line, e.g. ``[client, '-t', 'Wifi', '192.168.1.7']``.

    The real client accepts ``-s <service port>`` and ``-m <media port>`` before
    the server address (verified with ``micclient -h``, v4.6); defaults are
    omitted so the log stays readable.

    Raises :class:`~womic_gui.validation.ValidationError` for a bad target, so
    the GUI can refuse to start a doomed process.
    """
    label = validation.transport_label(transport)
    endpoint = validation.validate_endpoint(target, label)
    command = [str(binary), "-t", label]
    if service_port is not None:
        port = validation.validate_port(service_port, name="service port")
        if port != DEFAULT_SERVICE_PORT:
            command += ["-s", str(port)]
    if media_port is not None:
        port = validation.validate_port(media_port, name="media port")
        if port != DEFAULT_MEDIA_PORT:
            command += ["-m", str(port)]
    command.append(endpoint)
    return command


@dataclass
class RunningClient:
    """A WO Mic process discovered on the system (possibly not started by us)."""

    pid: int
    command: str

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return f"pid {self.pid}: {self.command}"


def _iter_proc_cmdlines(proc_root: str | os.PathLike = "/proc"):
    root = Path(proc_root)
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not raw:
            continue
        yield int(entry.name), [part for part in raw.decode(errors="replace").split("\0") if part]


def _looks_like_client(argv: Sequence[str], patterns: Sequence[str]) -> bool:
    """True when one *argument* is the client binary, not just any mention of it.

    Matching the whole command line is a trap: a shell or a test runner whose
    arguments happen to contain the client path would match, and then we would
    signal ourselves.  So match the basename of a single, space-free argument.
    """
    prefixes = tuple(pattern.lower() for pattern in patterns)
    for arg in argv:
        if not arg or " " in arg:
            continue
        base = arg.rsplit("/", 1)[-1].lower()
        if base.startswith(prefixes):
            return True
    return False


def _process_tree(pid: int, proc_root: Path, limit: int = 12) -> set[int]:
    """*pid* plus its ancestors - never signal our own shell out from under us."""
    seen: set[int] = set()
    current = pid
    for _ in range(limit):
        if current <= 0 or current in seen:
            break
        seen.add(current)
        try:
            stat = (proc_root / str(current) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            break
        # Fields after "(comm)": state ppid ... ; comm may contain spaces/parens.
        try:
            current = int(stat.rsplit(")", 1)[-1].split()[1])
        except (IndexError, ValueError):
            break
    return seen


def find_running_clients(
    proc_root: str | os.PathLike = "/proc",
    patterns: Sequence[str] = ("micclient",),
    skip_pid: int | None = None,
) -> list[RunningClient]:
    """Scan ``/proc`` for WO Mic client processes.

    Starting a second client while one is connected makes both unusable, so the
    GUI checks first - the same guard the community shell script implements with
    ``ps aux | grep '[m]icclient'``, but strict enough that it can never match a
    shell, a test runner or ourselves.
    """
    root = Path(proc_root)
    skip_pid = os.getpid() if skip_pid is None else skip_pid
    ignored = _process_tree(skip_pid, root)
    found: list[RunningClient] = []
    for pid, argv in _iter_proc_cmdlines(root):
        if pid in ignored:
            continue
        command = " ".join(argv)
        if any(marker in command.lower() for marker in APP_MARKERS):
            continue
        if _looks_like_client(argv, patterns):
            found.append(RunningClient(pid=pid, command=command))
    return found


def terminate_pids(pids: Sequence[int], sig: int = signal.SIGINT, grace: float = 2.0) -> list[str]:
    """Signal helper for stale clients found by :func:`find_running_clients`."""
    notes: list[str] = []
    for pid in pids:
        try:
            os.kill(pid, sig)
            notes.append(f"sent {signal.Signals(sig).name} to pid {pid}")
        except ProcessLookupError:
            notes.append(f"pid {pid} already gone")
        except PermissionError:
            notes.append(f"not allowed to signal pid {pid}")
    if pids and grace:
        time.sleep(grace)
    return notes


class WoMicClient:
    """A single run of the WO Mic client."""

    def __init__(
        self,
        binary: str | os.PathLike,
        transport: str,
        target: str,
        *,
        on_output: OutputCallback | None = None,
        on_exit: ExitCallback | None = None,
        extract_and_run: bool = False,
        service_port: int | None = None,
        media_port: int | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.binary = Path(binary)
        self.transport = validation.transport_label(transport)
        self.target = validation.validate_endpoint(target, self.transport)
        self.service_port = service_port
        self.media_port = media_port
        self.on_output = on_output or (lambda line: None)
        self.on_exit = on_exit or (lambda code: None)
        self.extract_and_run = extract_and_run
        self.extra_env = dict(extra_env or {})
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()
        self._started_at: float | None = None

    # ------------------------------------------------------------------ state
    @property
    def command(self) -> list[str]:
        return build_command(
            self.binary,
            self.transport,
            self.target,
            service_port=self.service_port,
            media_port=self.media_port,
        )

    def command_line(self) -> str:
        """Shell-ish rendering for the log pane (quoted, copy/pasteable)."""
        import shlex

        return " ".join(shlex.quote(part) for part in self.command)

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def uptime(self) -> float:
        return 0.0 if self._started_at is None else time.monotonic() - self._started_at

    @property
    def returncode(self) -> int | None:
        return self._proc.poll() if self._proc else None

    def preflight(self) -> list[str]:
        """Cheap, non-fatal warnings worth printing before starting."""
        notes: list[str] = []
        if not self.binary.is_file():
            notes.append(f"client binary not found: {self.binary}")
        elif not discovery.is_appimage(self.binary):
            notes.append(f"{self.binary.name} is not an ELF/AppImage payload")
        elif not discovery.ensure_executable(self.binary):
            notes.append(f"{self.binary} is not executable - run: chmod +x {self.binary}")
        if not discovery.loopback_loaded() and "WOMIC_ALSA_REDIRECT" not in self.extra_env:
            notes.append(
                "snd-aloop is not loaded, and the client exits immediately with "
                "'Please first load ALSA snd-aloop.' - load the module first."
            )
        return notes

    # ------------------------------------------------------------------ life
    def start(self) -> int:
        """Launch the client; returns its PID. Raises :class:`ClientError`."""
        if self.is_running:
            raise ClientError("A WO Mic client is already running from this window.")
        if not self.binary.is_file():
            raise ClientError(f"Client binary not found: {self.binary}")
        if not discovery.ensure_executable(self.binary):
            raise ClientError(
                f"{self.binary} is not executable (chmod +x failed - check permissions)."
            )

        env = dict(os.environ)
        env.update(self.extra_env)
        if self.extract_and_run:
            # Workaround for hosts without libfuse2: unpack instead of mounting.
            env["APPIMAGE_EXTRACT_AND_RUN"] = "1"

        try:
            proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                self.command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                cwd=str(self.binary.parent),
                env=env,
                start_new_session=True,  # own process group => clean signals
            )
        except PermissionError:
            raise ClientError(
                f"Not allowed to execute {self.binary}. Try: chmod +x {self.binary}"
            ) from None
        except OSError as exc:
            raise ClientError(f"Could not start {self.binary.name}: {exc}") from exc

        with self._lock:
            self._proc = proc
            self._started_at = time.monotonic()
        self._reader = threading.Thread(
            target=self._pump_output, args=(proc,), name="womic-client-reader", daemon=True
        )
        self._reader.start()
        return proc.pid

    def _pump_output(self, proc: subprocess.Popen[str]) -> None:
        stream = proc.stdout
        if stream is not None:
            try:
                for line in stream:
                    self.on_output(line.rstrip("\n"))
            except (OSError, ValueError):
                pass
            finally:
                try:
                    stream.close()
                except OSError:
                    pass
        code = proc.wait()
        self.on_exit(code)

    def stop(self, log: OutputCallback | None = None) -> str:
        """Stop the client: SIGINT first (it disconnects), then SIGTERM, then SIGKILL."""
        note = log or (lambda line: None)
        with self._lock:
            proc = self._proc
        if proc is None:
            return "no client was started from this window"
        if proc.poll() is not None:
            return f"client already exited with code {proc.returncode}"

        for sig, grace, label in (
            (signal.SIGINT, SIGINT_GRACE, "SIGINT (disconnect)"),
            (signal.SIGTERM, SIGTERM_GRACE, "SIGTERM"),
        ):
            self._signal(proc, sig)
            try:
                proc.wait(timeout=grace)
                return f"stopped with {label}, exit code {proc.returncode}"
            except subprocess.TimeoutExpired:
                note(f"no exit after {label}, escalating")

        try:
            proc.kill()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"failed to kill the client: {exc}"
        return f"killed (SIGKILL), exit code {proc.returncode}"

    @staticmethod
    def _signal(proc: subprocess.Popen[str], sig: int) -> None:
        try:
            os.killpg(os.getpgid(proc.pid), sig)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.send_signal(sig)
            except OSError:
                pass

    def wait(self, timeout: float | None = None) -> int | None:
        if self._proc is None:
            return None
        try:
            return self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
