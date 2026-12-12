"""Command line entry points.

``python -m womic_gui`` opens the window.  The other modes exist because a
desktop GUI is not always what you want:

* ``--check``    pre-flight report for a headless/SSH machine or a bug report
* ``--devices``  list the ALSA capture devices and the candidate loopback names
* ``--connect``  run the client in the foreground, streaming its log to stdout
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time

from . import APP_NAME, __version__, audio, client, config, discovery, validation

EXIT_OK = 0
EXIT_PROBLEM = 1
EXIT_USAGE = 2
EXIT_CLIENT_FAILED = 3

#: Shown when this Python has no tkinter - a separate package on every distro.
TKINTER_HELP = """\
WoMic-gui needs Tk for its window, and this Python has no tkinter.

  Debian/Ubuntu : sudo apt install python3-tk
  Fedora        : sudo dnf install python3-tkinter
  Arch          : sudo pacman -S tk

The headless report works without it:
  python3 -m womic_gui --check
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="womic-gui",
        description=f"{APP_NAME} - a GUI (and thin CLI) for the WO Mic Linux client.",
        epilog="The official WO Mic Linux client is a closed-source AppImage from "
        f"wolicheng.com: {discovery.DOCS_URL}",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument(
        "--client", metavar="PATH",
        help="path to micclient-x86_64.AppImage (otherwise searched for)",
    )
    parser.add_argument(
        "--transport", choices=["Wifi", "Bluetooth"], default=None,
        help="override the remembered transport",
    )

    modes = parser.add_argument_group("modes")
    modes.add_argument(
        "--check", action="store_true",
        help="print the system/user report and exit (1 if something is blocking)",
    )
    modes.add_argument(
        "--json", action="store_true", help="with --check: print JSON instead of text",
    )
    modes.add_argument(
        "--devices", action="store_true",
        help="list ALSA capture devices and the loopback device names to try",
    )
    modes.add_argument(
        "--connect", nargs=2, metavar=("TRANSPORT", "TARGET"),
        help="run the client in the foreground (TRANSPORT is Wifi or Bluetooth)",
    )
    modes.add_argument(
        "--service-port", type=int, metavar="PORT",
        help=f"with --connect: client -s option (default {client.DEFAULT_SERVICE_PORT})",
    )
    modes.add_argument(
        "--media-port", type=int, metavar="PORT",
        help=f"with --connect: client -m option (default {client.DEFAULT_MEDIA_PORT})",
    )
    modes.add_argument(
        "--extract-and-run", action="store_true",
        help="with --connect: set APPIMAGE_EXTRACT_AND_RUN=1 (no FUSE needed)",
    )
    return parser


# --------------------------------------------------------------------- modes
def cmd_check(args: argparse.Namespace) -> int:
    report = discovery.system_report(args.client)
    if args.json:
        print(
            json.dumps(
                {
                    "app": f"{APP_NAME} {__version__}",
                    "ok": report.ok,
                    "checks": [check.as_dict() for check in report.checks],
                },
                indent=2,
            )
        )
    else:
        print(f"{APP_NAME} {__version__} - system report\n")
        print(report.render())
        print()
        fails = report.critical_failures
        if fails:
            print(f"{len(fails)} blocking issue(s): " + ", ".join(c.name for c in fails))
        else:
            print("No blocking issues found.")
    return EXIT_OK if report.ok else EXIT_PROBLEM


def cmd_devices(args: argparse.Namespace) -> int:
    devices = audio.list_capture_devices()
    if devices:
        print("ALSA capture devices (arecord -l):")
        for device in devices:
            print(f"  {device.hw:<16} {device.card_id}: {device.device_name}")
    else:
        print("No ALSA capture devices reported (is alsa-utils installed and a sound stack running?)")
    print("\nCandidate device strings for the WO Mic loopback:")
    for candidate in audio.device_choices(devices):
        marker = "  <- official WO Mic instructions" if candidate == audio.DOC_DEVICE else ""
        print(f"  {candidate}{marker}")
    print(
        "\nThe client writes into the loopback card and applications read it back; if a "
        "recording is silent, try the next device in this list."
    )
    return EXIT_OK


def cmd_connect(args: argparse.Namespace) -> int:
    transport_arg, target_arg = args.connect
    try:
        transport = validation.transport_label(transport_arg)
        target = validation.validate_endpoint(target_arg, transport)
    except validation.ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    binary = discovery.find_client_binary(args.client)
    if binary is None:
        print(
            f"error: {discovery.CLIENT_FILENAME} not found.\n"
            f"       download it from {discovery.DOWNLOAD_URL}\n"
            "       or pass --client /path/to/micclient-x86_64.AppImage",
            file=sys.stderr,
        )
        return EXIT_USAGE

    version = discovery.client_version(binary)
    if version:
        print(f"client: {binary} ({version})", flush=True)

    def on_output(line: str) -> None:
        print(f"[client] {line}", flush=True)
        diagnosis = client.diagnose(line)
        if diagnosis is not None and diagnosis.hint:
            print(f"[hint]   {diagnosis.hint}", flush=True)

    instance = client.WoMicClient(
        binary,
        transport,
        target,
        on_output=on_output,
        extract_and_run=args.extract_and_run,
        service_port=args.service_port,
        media_port=args.media_port,
    )
    for note in instance.preflight():
        print(f"warning: {note}", file=sys.stderr)
    print(f"$ {instance.command_line()}", flush=True)

    def on_signal(signum, _frame):  # pragma: no cover - signal path
        print(f"\n{signal.Signals(signum).name} - disconnecting ...", flush=True)
        print(instance.stop(log=lambda line: print(f"[stop] {line}", flush=True)))
        raise SystemExit(EXIT_OK)

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    try:
        pid = instance.start()
    except client.ClientError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CLIENT_FAILED

    print(f"client started with pid {pid}; press Ctrl-C to disconnect", flush=True)
    while True:
        code = instance.wait(timeout=0.2)
        if code is not None:
            print(f"client exited with code {code}", flush=True)
            return EXIT_OK if code == 0 else EXIT_CLIENT_FAILED


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.check:
        return cmd_check(args)
    if args.devices:
        return cmd_devices(args)
    if args.connect:
        return cmd_connect(args)

    settings = config.Settings.load()
    if args.client:
        settings.client_path = args.client
    if args.transport:
        settings.transport = validation.transport_label(args.transport)
    if args.extract_and_run:
        settings.extract_and_run = True

    # Imported late so --check/--devices/--connect still work without tkinter.
    try:
        from . import app
    except ImportError as exc:
        if "tkinter" not in str(exc):
            raise
        print(TKINTER_HELP, file=sys.stderr)
        return EXIT_USAGE

    return app.run(settings)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
