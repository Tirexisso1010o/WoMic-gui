"""Headless GUI smoke test: build the real window, drive it, prove it works.

Two phases:

1. **Stub client** - a script that speaks the same argv and disconnects on
   SIGINT, so the happy path (connect, status pill, log, disconnect) is asserted
   deterministically on any machine.
2. **Real client** (``--real-client``) - the actual ``micclient-x86_64.AppImage``
   if you have it.  Its behaviour depends on the host (it refuses to start
   without snd-aloop), so the assertions are about *what the GUI did with it*:
   the output reached the log, the failure was explained, and nothing got stuck.

It never touches your real settings (XDG_CONFIG_HOME is redirected to a temporary
directory) and it stubs the modal dialogs, so it cannot block or clobber
anything.  Needs a display; on a headless machine run it under Xvfb:

    DISPLAY=:99 python3 scripts/gui_smoke.py --screenshot docs/screenshot.png
    DISPLAY=:99 python3 scripts/gui_smoke.py \
        --real-client ~/Downloads/micclient-x86_64.AppImage

Exit code 0 = every check passed.
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from womic_gui import config, discovery  # noqa: E402
from womic_gui import app as app_module  # noqa: E402

STUB_CLIENT = '''\
#!{python}
import signal, sys, time

def bye(signum, frame):
    print("stub client received signal {{}}, disconnecting".format(signum), flush=True)
    sys.exit(0)

for _sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(_sig, bye)

print("stub WO Mic client argv: " + " ".join(sys.argv[1:]), flush=True)
print("streaming into the snd-aloop card ...", flush=True)
while True:
    time.sleep(0.05)
'''

#: Any of these in the log means the GUI explained why the real client failed.
REAL_CLIENT_EXPLANATIONS = ("snd-aloop", "Load snd-aloop", "libfuse", "Extract & run")


class FakeDialogs:
    """Stand-in for tkinter.messagebox: records calls, never blocks."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    def _record(self, kind: str, result=None):
        def handler(title, message=None, *args, **kwargs):
            self.calls.append((kind, (title, message)))
            return result

        return handler

    def __getattr__(self, name):  # pragma: no cover - trivial dispatch
        return self._record(name, True if name.startswith("ask") else None)


def pump(root: tk.Tk, seconds: float) -> None:
    """Run the Tk event loop (and therefore the app's queue) for a while."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        root.update()
        time.sleep(0.02)


def screenshot(path: Path, size: str) -> bool:
    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("screenshot: ffmpeg not found, skipping")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-f", "x11grab", "-draw_mouse", "0", "-video_size", size,
        "-i", os.environ.get("DISPLAY", ":0"),
        "-frames:v", "1", "-y", str(path),
    ]
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        print(f"screenshot: ffmpeg failed: {proc.stderr.strip()}")
        return False
    print(f"screenshot: {path} ({path.stat().st_size} bytes)")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--real-client", type=Path,
                        help="also drive the real micclient AppImage (phase 2)")
    parser.add_argument("--device",
                        help="run the audio test against this ALSA device (phase 3)")
    parser.add_argument("--screenshot", type=Path, help="write a PNG screenshot here")
    parser.add_argument("--screen-size", default="1280x800", help="for x11grab")
    parser.add_argument("--geometry", default="1280x800+0+0", help="window geometry")
    parser.add_argument("--settle", type=float, default=2.0, help="seconds to let tasks finish")
    args = parser.parse_args(argv)

    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("no display available - run this under Xvfb, e.g.:")
        print('  xvfb-run -s "-screen 0 1280x800x24" python3 scripts/gui_smoke.py')
        return 2

    tmp = tempfile.TemporaryDirectory(prefix="womic-gui-smoke-")
    os.environ["XDG_CONFIG_HOME"] = tmp.name  # never touch the real settings file
    os.environ["WOMIC_GUI_NO_OPEN"] = "1"     # do not launch xdg-open

    stub = Path(tmp.name) / discovery.CLIENT_FILENAME
    stub.write_text(STUB_CLIENT.format(python=sys.executable), encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    real = args.real_client
    if real is not None and not real.is_file():
        print(f"error: --real-client {real} is not a file")
        return 2

    dialogs = FakeDialogs()
    app_module.messagebox = dialogs  # type: ignore[assignment]

    settings = config.Settings(
        transport="Wifi",
        wifi_host="192.168.1.42",
        client_path=str(real or stub),
        geometry=args.geometry,
        record_dir=str(Path(tmp.name) / "recordings"),
    )
    settings.save()

    failures: list[str] = []

    def expect(condition: bool, description: str) -> None:
        print(f"  {'PASS' if condition else 'FAIL'}  {description}")
        if not condition:
            failures.append(description)

    print("building the window ...")
    root = tk.Tk()
    window = app_module.WoMicGui(root, settings)
    pump(root, args.settle)

    # ------------------------------------------------------------------ phase 1
    print("1. window and stub client (happy path)")
    window.var_client.set(str(stub))
    expect(window.root.winfo_exists() == 1, "window exists")
    expect("WoMic-gui" in window.root.title(), f"title is {window.root.title()!r}")
    expect(window.report is not None, "system report produced")
    expect(bool(window._check_rows), "system check rows rendered")
    expect(not window.btn_connect.instate(["disabled"]), "Connect button enabled")

    print("   sound server")
    stack = window.stack
    expect(stack is not None, "sound server detected")
    label = window.var_server.get()
    expect(bool(label) and label != "detecting...", f"server row reads {label!r}")
    if stack is not None and stack.has_server:
        expect(not window.btn_create_mic.instate(["disabled"]),
               f"Create virtual mic enabled ({stack.kind})")
    else:
        expect(window.btn_create_mic.instate(["disabled"]),
               "Create virtual mic disabled without a running server")

    window.connect()
    pump(root, max(args.settle, 2.5))
    log = window.log_widget.get("1.0", "end")
    expect(window.instance is not None and window.instance.is_running, "client process is running")
    expect(window.var_status.get().startswith("Connected"),
           f"status pill reads {window.var_status.get()!r}")
    expect(window.btn_disconnect.instate(["!disabled"]), "Disconnect button enabled")
    expect("stub WO Mic client argv: -t Wifi 192.168.1.42" in log,
           "client output with the expected argv appears in the log")
    expect("Downloading" not in window.var_status.get(), "no download in progress")

    window.disconnect()
    pump(root, args.settle + 1.0)
    expect(window.var_status.get() == "Idle", f"status back to Idle ({window.var_status.get()!r})")
    expect("SIGINT" in window.log_widget.get("1.0", "end"), "the client was stopped with SIGINT")

    # ------------------------------------------------------------------ phase 2
    if real is not None:
        print(f"2. real client: {real}")
        window.var_client.set(str(real))
        window.refresh_checks()
        pump(root, max(args.settle, 2.5))
        version = discovery.client_version(real)
        print(f"   client -v reports: {version or 'unknown'}")
        expect(version is not None, "the client identifies itself")

        window.connect()
        pump(root, max(args.settle, 3.0) + 2.0)
        log = window.log_widget.get("1.0", "end")
        started = window.instance is not None and window.instance.is_running
        explained = any(token in log for token in REAL_CLIENT_EXPLANATIONS)
        expect(started or explained, "the client runs, or its refusal is explained")
        expect(window.var_status.get() != "Connecting",
               f"status is not stuck on Connecting ({window.var_status.get()!r})")
        if started:
            window.disconnect()
            pump(root, args.settle + 1.0)
        else:
            expect(window.var_status.get() == "Idle",
                   f"a failed start returns the pill to Idle ({window.var_status.get()!r})")

    # ------------------------------------------------------------------ phase 3
    if args.device:
        print(f"3. virtual microphone test on {args.device}")
        window.var_device.set(args.device)
        window.var_seconds.set(2)
        window.record_test()
        pump(root, 2.0 + args.settle + 2.0)  # arecord -d 2 plus analysis
        level = window.var_level.get()
        print(f"   level: {level}")
        expect("dBFS" in level, "the audio test produced a level reading")
        expect(not level.startswith("failed"), "the recording was analysed, not rejected")
        expect(window.var_status.get() == "Idle",
               f"status returned to Idle after recording ({window.var_status.get()!r})")

    if args.screenshot:
        # Taken last so the screenshot shows the finished state, level included.
        screenshot(args.screenshot, args.screen_size)

    print("4. shutdown")
    root.destroy()

    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("all GUI smoke checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
