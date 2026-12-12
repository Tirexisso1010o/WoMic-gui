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
APP_MARKERS = ("womic_gui", "womic-gui", "womic_gui.app")

OutputCallback = Callable[[str], None]
ExitCallback = Callable[[int | None], None]


class ClientError(RuntimeError):
    """A problem the user can act on (missing binary, bad target, busy port)."""


def build_command(binary: str | os.PathLike, transport: str, target: str) -> list[str]:
    """Build the client command line, e.g. ``[client, '-t', 'Wifi', '192.168.1.7']``.

    Raises :class:`~womic_gui.validation.ValidationError` for a bad target, so
    the GUI can refuse to start a doomed process.
    """
    label = validation.transport_label(transport)
    endpoint = validation.validate_endpoint(target, label)
    return [str(binary), "-t", label, endpoint]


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


def find_running_clients(
    proc_root: str | os.PathLike = "/proc",
    patterns: Sequence[str] = ("micclient",),
    skip_pid: int | None = None,
) -> list[RunningClient]:
    """Scan ``/proc`` for WO Mic client processes.

    Starting a second client while one is connected makes both unusable, so the
    GUI checks first - the same guard the community shell script implements with
    ``ps aux | grep '[m]icclient'``.
    """
    skip_pid = os.getpid() if skip_pid is None else skip_pid
    found: list[RunningClient] = []
    for pid, argv in _iter_proc_cmdlines(proc_root):
        if pid == skip_pid:
            continue
        command = " ".join(argv)
        lowered = command.lower()
        if any(marker in lowered for marker in APP_MARKERS):
            continue  # our own launcher/interpreter, not the client
        if any(pattern.lower() in lowered for pattern in patterns):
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
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.binary = Path(binary)
        self.transport = validation.transport_label(transport)
        self.target = validation.validate_endpoint(target, self.transport)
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
        return build_command(self.binary, self.transport, self.target)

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
        if not discovery.loopback_loaded():
            notes.append(
                "snd-aloop is not loaded: the client will stream but no application "
                "can capture the audio until 'modprobe snd-aloop' succeeds."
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
