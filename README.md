# WoMic-gui

A desktop GUI for the **WO Mic Linux client** — the AppImage that turns an
Android phone into a microphone for a Linux PC.

![WoMic-gui window](docs/screenshot.png)

*The screenshot is a real run (the GUI smoke test connecting to a stub client in a
container with no sound stack). The check panel is doing its job: it reports what is
missing instead of pretending the microphone works.*

## Why

WO Mic's Linux client is a closed-source, x86_64-only AppImage with no installer and
no interface. Using it means remembering three shell incantations:

```console
$ sudo modprobe snd-aloop                                        # 1. virtual sound card
$ ./micclient-x86_64.AppImage -t Wifi 192.168.1.42               # 2. connect the phone
$ arecord -c 1 -r 48000 -f S16_LE -D "hw:CARD=Loopback,DEV=1,SUBDEV=0" out.wav  # 3. verify
```

WoMic-gui does those for you, watches the client's output, checks the environment
*before* you wonder why nothing records, and measures a test recording so "silence"
is reported as silence rather than assumed to work.

## What it does / does not do

| Does | Does not |
|---|---|
| Drives the official client with validated arguments | Reimplement the WO Mic protocol |
| Finds, verifies and can download `micclient-x86_64.AppImage` | Bundle or modify the client |
| Reports `snd-aloop`, ALSA, FUSE and tool availability | Touch your audio configuration |
| Streams the client log, connect/disconnect, uptime | Pair Bluetooth devices (the OS does that) |
| Records a test sample and measures RMS/dBFS | Support non-x86_64 machines (no official client) |

The client stays the source of truth for the audio; this project is the missing
front-end.

## Requirements

* Linux **x86_64** (the official client is x86_64-only)
* Python **3.10+** with `tkinter` (Debian/Ubuntu: `python3-tk`, Fedora: `python3-tkinter`)
* The official client: `micclient-x86_64.AppImage` — download it from
  <https://wolicheng.com/womic/wo_mic_linux.html> or with the button in the app
* `snd-aloop` kernel module (usually in `linux-modules-extra` / `kmod`), and
  `alsa-utils` for `arecord`/`aplay`
* For Bluetooth transport: a paired phone (the address is in
  *Settings → About phone → Status*)

## Install

```console
$ git clone https://github.com/Tirexisso1010o/WoMic-gui.git
$ cd WoMic-gui
$ ./install.sh            # ~/.local/bin/womic-gui + menu entry + icon, no root
$ womic-gui
```

Or run it straight from the checkout, no installation at all:

```console
$ ./bin/womic-gui
```

<details>
<summary>What the window does, panel by panel</summary>

1. **Connection** — pick Wi-Fi (IP address) or Bluetooth (MAC address), point at the
   client binary, then *Connect*. The target field remembers what you typed before,
   *Check phone* probes TCP 8125 to tell "network problem" apart from "audio problem",
   and *Extract & run* covers machines where the AppImage cannot self-mount
   (`APPIMAGE_EXTRACT_AND_RUN=1`).
2. **System check** — live pass/warn/fail list for the client binary, `snd-aloop`,
   the Loopback sound card, `arecord`/`aplay`, FUSE and privilege helpers, each with a
   concrete fix. *Load snd-aloop* tries `pkexec`, `sudo -n` and `doas` for you.
3. **Log** — everything the client prints, timestamped, copyable, saveable.
   **Virtual microphone test** records from the loopback device, shows a level meter
   and tells you which device actually carries sound.

</details>

## Command line

The GUI is the main thing, but the same checks work without a display:

```console
$ python3 -m womic_gui --check              # pre-flight report (exit 1 if blocking)
$ python3 -m womic_gui --check --json       # same, machine readable
$ python3 -m womic_gui --devices            # ALSA capture devices + device strings to try
$ python3 -m womic_gui --connect Wifi 192.168.1.42   # run the client in the foreground
```

`--check` looks like this on a machine that is *not* ready (real output):

```text
[ FAIL ] WO Mic client: micclient-x86_64.AppImage not found
          -> Use 'Download client' in the GUI, or run: curl -L -o micclient-x86_64.AppImage https://wolicheng.com/womic/softwares/micclient-x86_64.AppImage
[ FAIL ] ALSA: /proc/asound is missing - no ALSA sound stack in this environment
[ WARN ] arecord: arecord not on $PATH (needed to record/verify the virtual microphone)
          -> Install alsa-utils to get arecord.
[ WARN ] FUSE (AppImage): fusermount not found
          -> Without FUSE the AppImage cannot self-mount: tick 'Extract & run' in the GUI.
```

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Cannot open a window` | No graphical session (SSH, container) | Use `--check`, or run it inside your desktop session |
| Client exits instantly with `libfuse.so.2` error | AppImage cannot self-mount | Tick **Extract & run**, or install `libfuse2` |
| Client connects, but apps record silence | `snd-aloop` not loaded, or wrong device | **Load snd-aloop**, then use **Record test** to find the device that carries audio |
| Every loopback device is silent | Card muted | `amixer -c Loopback sset all unmute` |
| `Check phone` fails | Phone server not started, different network, firewall | Start the Wi-Fi server in the app; allow TCP 8125 + UDP 41925 |
| "A WO Mic client is already running" | An earlier instance survived | Let the dialog stop it, or `pkill -INT micclient` |
| Bluetooth connect fails | Wrong address format or not paired | Use `1A:2B:3C:4D:5E:6F` (bare `1A2B3C4D5E6F` also works) and pair in the OS first |
| `... has a leading zero in an octet` | `192.168.001.7` | `192.168.1.7` |

The loopback card is full duplex and the subdevice pairing differs between kernel
versions, which is why the GUI offers several candidates and measures the result
rather than hardcoding one.

## Testing

```console
$ python3 -m unittest discover -s tests -t .     # 93 unit tests, ~1.3 s
```

The suite covers the parts that break silently: address/MAC parsing, atomic settings
writes, `/proc/asound` parsing, AppImage detection and download verification (against a
local HTTP server), ALSA command lines, RMS/dBFS maths on synthetic PCM, process
lifecycle — including a real start/stop round trip against a stub client — and the CLI
modes.

The window itself is exercised by a headless smoke test that builds the real Tk window,
lets the system check finish, connects to a stub client, asserts the status pill, the
buttons and the log content, then disconnects:

```console
$ xvfb-run -s "-screen 0 1280x800x24" python3 scripts/gui_smoke.py [--screenshot out.png]
```

It redirects `XDG_CONFIG_HOME` to a temporary directory, so your settings are never
touched.

## Layout

```
womic_gui/
  validation.py   IPv4 / Bluetooth parsing with actionable errors
  config.py       XDG settings file, written atomically, corruption-tolerant
  discovery.py    client lookup + download, /proc/asound probing, system report
  audio.py        ALSA device discovery, arecord/aplay commands, RMS/dBFS analysis
  client.py       process manager: validated argv, streamed log, /proc scan, signals
  app.py          the Tkinter window (Tk touched from the main thread only)
  __main__.py     CLI: --check, --devices, --connect, GUI by default
bin/womic-gui     run from a checkout     install.sh   per-user install
scripts/gui_smoke.py  headless GUI smoke test (and screenshots)
```

Nothing outside the standard library is required, and the core modules never touch
Tk, a display or a sound card — which is why they are testable anywhere.

## Notes and limitations

* Not affiliated with wolicheng.com. The WO Mic client is their software; this project
  only starts it, watches it and prepares the environment. Client downloads come from
  their official URL.
* Wi-Fi and Bluetooth only — the Linux client documents no USB transport.
* `snd-aloop` is an ALSA module; under PipeWire the Loopback card shows up as an ALSA
  device and can be selected as usual.
* There is no automatic phone discovery: the app shows the IP, and you type it here.
* Loading kernel modules needs root, so that one action will show your desktop's
  authentication dialog.
* MIT licensed (see `LICENSE`).
