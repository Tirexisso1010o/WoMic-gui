# WoMic-gui

A desktop GUI for the **WO Mic Linux client** — the AppImage that turns an
Android phone into a microphone for a Linux PC.

![WoMic-gui window](docs/screenshot.png)

*A real run: the official client detected (v4.6), the check panel reporting what this
machine is missing, and a test recording that was actually measured. Nothing here is
mocked up.*

## Why

WO Mic's Linux client is a closed-source, x86_64-only AppImage with no installer and
no interface. Using it means remembering three shell incantations:

```console
$ sudo modprobe snd-aloop                                        # 1. virtual sound card
$ ./micclient-x86_64.AppImage -t Wifi 192.168.1.42               # 2. connect the phone
$ arecord -c 1 -r 48000 -f S16_LE -D "hw:CARD=Loopback,DEV=1,SUBDEV=0" out.wav  # 3. verify
```

...and, when it fails, decoding messages like `Please first load ALSA snd-aloop.` or
`Cannot get card index for Loopback`. WoMic-gui does the bookkeeping: it finds and
verifies the client, prepares the environment, runs it with the right arguments,
watches its output, explains what it means, and measures a test recording so silence
is reported as silence instead of being assumed to work.

## What it does / does not do

| Does | Does not |
|---|---|
| Drives the official client with validated arguments (`-t`, `-s`, `-m`) | Reimplement the WO Mic protocol |
| Bridges the loopback into PipeWire/PulseAudio as a normal microphone | Install or configure your sound server |
| Finds, verifies, versions and can download `micclient-x86_64.AppImage` | Bundle or modify the client |
| Reports `snd-aloop`, ALSA, FUSE and tool availability | Touch your audio configuration |
| Streams the client log, explains known failures, connect/disconnect/uptime | Pair Bluetooth devices (the OS does that) |
| Records a test sample and measures RMS/dBFS/peak, ALSA or server source | Support non-x86_64 machines (no official client) |

The client stays the source of truth for the audio; this project is the missing
front-end.

## Requirements

* Linux **x86_64** (the official client is x86_64-only)
* Python **3.10+** with `tkinter` — install your distro's package (`python3-tk` on
  Debian/Ubuntu, `python3-tkinter` on Fedora) and use the distro interpreter. Tk 8.6
  and 9.x both work; a pyenv/uv-built Python that bundles its own Tk can crash with
  libxcb assertions (see *Troubleshooting*).
* The official client: `micclient-x86_64.AppImage` — download it from
  <https://wolicheng.com/womic/wo_mic_linux.html> or with the button in the app
* `snd-aloop` kernel module (usually in `linux-modules-extra` / `kmod`), and
  `alsa-utils` for `arecord`/`aplay`
* On PipeWire or PulseAudio (i.e. most desktops): `pactl` (from `pipewire-pulse`
  or `pulseaudio-utils`) and `parec` so the loopback can be exposed to
  applications as a normal microphone — the GUI has a button for it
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

Or let Python manage it (needs `pipx` or `pip`; still requires the distro `tkinter`):

```console
$ pipx install git+https://github.com/Tirexisso1010o/WoMic-gui.git
$ womic-gui
```

<details>
<summary>What the window does, panel by panel</summary>

1. **Connection** — pick Wi-Fi (IP address) or Bluetooth (MAC address), point at the
   client binary, then *Connect*. The target field remembers what you typed before,
   *Check phone* probes the control port to tell "network problem" apart from "audio
   problem", the ports row maps to the client's `-s`/`-m`, and *Extract & run* covers
   machines where the AppImage cannot self-mount (`APPIMAGE_EXTRACT_AND_RUN=1`).
2. **System check** — a scrollable pass/warn/fail list for the client binary, its
   version, `snd-aloop`, the Loopback sound card, `arecord`/`aplay`, FUSE and
   privilege helpers, each with a concrete fix. *Load snd-aloop* tries `pkexec`,
   `sudo -n` and `doas` for you.
3. **Log** — everything the client prints, timestamped, copyable, saveable, with a
   plain-language hint the first time a known failure appears. **Virtual microphone
   test** records from the loopback device and reports a level meter plus a verdict
   ("silence", "clipping", "spiky - wrong device", ...).

</details>

## Command line

The GUI is the main thing, but the same checks work without a display:

```console
$ python3 -m womic_gui --check              # pre-flight report (exit 1 if blocking)
$ python3 -m womic_gui --check --json       # same, machine readable
$ python3 -m womic_gui --devices            # ALSA devices, loopback names, server sources
$ python3 -m womic_gui --virtual-mic        # expose the loopback to PipeWire/PulseAudio
$ python3 -m womic_gui --remove-virtual-mic # take it away again
$ python3 -m womic_gui --connect Wifi 192.168.1.42   # run the client in the foreground
$ python3 -m womic_gui --connect Wifi 192.168.1.42 --service-port 9000 --media-port 9001
```

Real output from a machine where the client is present but `snd-aloop` is not:

```text
$ ./bin/womic-gui --check
[  OK  ] WO Mic client: /home/you/Downloads/micclient-x86_64.AppImage
[  OK  ] Client version: v4.6
[ FAIL ] ALSA: /proc/asound is missing - no ALSA sound stack in this environment
[ WARN ] arecord: arecord not on $PATH (needed to record/verify the virtual microphone)

$ ./bin/womic-gui --connect Wifi 127.0.0.1
client: /home/you/Downloads/micclient-x86_64.AppImage (v4.6)
warning: snd-aloop is not loaded, and the client exits immediately with
         'Please first load ALSA snd-aloop.' - load the module first.
$ /home/you/Downloads/micclient-x86_64.AppImage -t Wifi 127.0.0.1
[client] ALSA lib pcm.c:2722:(snd_pcm_open_noupdate) Unknown PCM plughw:CARD=Loopback,DEV=0,SUBDEV=0
[client] Please first load ALSA snd-aloop.
[hint]   The client refuses to start without the loopback card. Click 'Load snd-aloop'
         (or run: sudo modprobe snd-aloop) and connect again.
client exited with code 2
```

## What the client actually does

Verified against `micclient-x86_64.AppImage` (**v4.6**) rather than assumed, because
the community scripts only document `-t`:

```text
micclient [options] <server address>
Options
	-t type 	type can be WIFI or Bluetooth
	-s port 	Service port
	-m port 	Media port
	-v 		Print version and exit
	-h 		Print this message and exit
```

* `-s` / `-m` are the control (8125) and media (41925) ports; the GUI passes them only
  when you change them.
* `-v` prints `WO Mic Client` / `v4.6` **even when the client cannot start**, which is
  how the version row in the check panel works.
* It checks ALSA *before* anything else and **exits with code 2** ("Please first load
  ALSA snd-aloop.") if the loopback card is missing — it will not even try to reach
  the phone. WoMic-gui says so before you connect instead of letting you wonder.
* It opens `plughw:CARD=Loopback,DEV=0,SUBDEV=0`, so capture from the matching device
  on the other half of the loopback. Because the subdevice pairing differs between
  kernel versions, the app offers several candidates and **measures** which one carries
  sound.
* Exit codes: `1` = usage, `2` = no loopback card, `255` = bad option/transport.

## PipeWire and PulseAudio

The client only writes into the ALSA `snd-aloop` card, and applications on a
modern desktop never look at ALSA — they ask PipeWire or PulseAudio for a source.
The bridge between the two is the `module-alsa-source` module, which **both**
sound servers implement (pipewire-pulse ships it as a built-in), with the same
options:

```console
$ pactl load-module module-alsa-source device=hw:CARD=Loopback,DEV=1,SUBDEV=0 \
      source_name=womic_gui source_properties=device.description=WoMic-gui \
      channels=1 rate=48000 format=s16le
```

That single command is what **Create virtual mic** runs (and what the CLI's
`--virtual-mic` runs). Afterwards every application — Discord, Zoom, OBS, Chrome,
Firefox — lists **“WoMic-gui”** as an ordinary microphone, and the app can make
it the default input.

| Your desktop | What WoMic-gui does | What you need |
|---|---|---|
| PipeWire (Fedora, Ubuntu 22.10+, Arch, …) | Detects `PipeWire (on …)` via `pactl info`, loads `module-alsa-source`, captures the test recording through `parec` | `pipewire-pulse` (usually already there) |
| PulseAudio (Ubuntu ≤ 22.04, many distros) | Same call, same module | `pulseaudio-utils` |
| Plain ALSA (no sound server) | Nothing to bridge: applications capture the loopback device directly | — |

Both are detected automatically and shown in the **Sound server** row;
**Remove** unloads the module again, and `--devices` prints the server, its
sources and whether the virtual mic already exists.

<details>
<summary>Keeping the virtual microphone across reboots</summary>

The module lives until the sound server restarts, so after a reboot (or a
PipeWire restart) it is gone. To make it permanent, autostart the same command:

```console
$ mkdir -p ~/.config/autostart
$ cat > ~/.config/autostart/womic-gui-mic.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=WoMic virtual microphone
Exec=sh -c 'sleep 3; pactl load-module module-alsa-source device=hw:CARD=Loopback,DEV=1,SUBDEV=0 source_name=womic_gui source_properties=device.description=WoMic-gui channels=1 rate=48000 format=s16le'
Terminal=false
EOF
```

On PipeWire you can instead drop the same line into
`~/.config/pipewire/pipewire-pulse.conf.d/womic.conf`; on PulseAudio, into
`~/.config/pulse/default.pa` as `load-module module-alsa-source …`.
Two details that bite: the description must not contain spaces (pactl splits its
arguments on them, with no quoting), and the loopback device has to exist before
the line runs (hence the `sleep 3`).
</details>

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Cannot open a window` | No graphical session (SSH, container) | Use `--check`, or run it inside your desktop session |
| `WoMic-gui needs Tk for its window` | `tkinter` is not installed | `sudo apt install python3-tk` (or your distro's equivalent) — the CLI still works |
| Window aborts with `xcb` / `unknown sequence number` | A Python that bundles its own Tk (pyenv, some standalone builds) on a host with a different libX11/libxcb | Use the distro interpreter with the distro `python3-tk`, or rebuild Python against the system Tcl/Tk |
| Client exits instantly, code 2 | `snd-aloop` not loaded | **Load snd-aloop**, then Connect again |
| Client exits instantly with `libfuse.so.2` error | AppImage cannot self-mount | Tick **Extract & run**, or install `libfuse2` |
| Client connects, but apps record silence | Wrong loopback device, or muted card | **Record test** to find the device that carries audio; `amixer -c Loopback sset all unmute` |
| Apps do not list any microphone | PipeWire/PulseAudio do not see the raw loopback | Click **Create virtual mic** (or `--virtual-mic`); the source appears as “WoMic-gui” |
| “No PipeWire/PulseAudio server” | Plain ALSA desktop, or the server is not running | Nothing to bridge — point the app at the ALSA loopback, or start your sound server |
| `pactl` not found | Client tools missing | Install `pulseaudio-utils` (PulseAudio) or `pipewire-pulse` (PipeWire) |
| Virtual mic disappears after a reboot | The module lives only as long as the server | Autostart the `pactl load-module …` line (see *PipeWire and PulseAudio*) |
| Level meter says "spiky, near-silent" | Right device, but uninitialised output | Try the next device in the list |
| `Check phone` fails | Phone server not started, other network, firewall | Start the Wi-Fi server in the app; allow TCP 8125 + UDP 41925 |
| "Another WO Mic client is already running" | An earlier instance survived | Let the dialog stop it, or `pkill -INT micclient` |
| Bluetooth connect fails | Wrong address format or not paired | Use `1A:2B:3C:4D:5E:6F` (bare `1A2B3C4D5E6F` also works) and pair in the OS first |
| `... has a leading zero in an octet` | `192.168.001.7` | `192.168.1.7` |

The loopback card is full duplex and the subdevice pairing differs between kernel
versions, which is why the GUI offers several candidates and measures the result
rather than hardcoding one.

## Testing

```console
$ python3 -m unittest discover -s tests -t .     # 155 unit tests, ~9 s
```

The suite covers what breaks silently: address/MAC/port parsing, atomic settings
writes, `/proc/asound` parsing, AppImage detection and download verification (against a
local HTTP server), ALSA command lines, RMS/dBFS maths on synthetic PCM, process
lifecycle (real start/stop round trips against stub clients), client-output diagnosis,
`/proc` scanning — including the case where the GUI's own shell happens to mention the
client — a real TCP probe against a listening socket, and the CLI modes.

The window itself is exercised by a headless smoke test with three phases:

```console
$ xvfb-run -s "-screen 0 1280x800x24" python3 scripts/gui_smoke.py \
      --real-client ~/Downloads/micclient-x86_64.AppImage \
      --device hw:CARD=Loopback,DEV=1,SUBDEV=0 \
      --screenshot out.png
```

1. **Stub client** — deterministic happy path: the window builds, the check renders,
   connect works, the status pill counts up, the log receives the client's argv, and
   disconnect sends SIGINT.
2. **Real client** — starts the actual AppImage and asserts that either it runs or its
   refusal is explained, and that nothing gets stuck.
3. **Audio test** — records from a real device with `arecord` and asserts that a level
   reading was produced and analysed.

It redirects `XDG_CONFIG_HOME` to a temporary directory and stubs the modal dialogs, so
your settings are never touched and it can never block.

### What has actually been run

| Python / Tk | Unit tests | CLI (`--check`, `--connect`) | Window (real client + real `arecord`) |
|---|---|---|---|
| 3.14 / Tk 9.0 | 155 pass | yes | **yes** — full smoke test, 24 checks |
| 3.13 / no tkinter | 155 pass (9 skipped) | yes | n/a — CLI reports the missing package |
| 3.10 / Tk 8.6 | 155 pass | yes | **not verifiable in the CI sandbox**: that standalone interpreter bundles its own Tk 8.6, which aborts in libxcb when the *first widget* is created (`tk.Label` alone reproduces it; identical code on Tk 9.0 is fine). A distro `python3-tk` links the system Tk and does not have that problem |

The sound-server work was verified against **real servers**, not mocks: a
userspace **PulseAudio 17.0** (virtual mic created as module 6, source `womic_gui`
with description `WoMic-gui`, then a real 3 s capture of a 440 Hz tone measured at
RMS 0.2589 / peak 0.37 — exactly the theoretical values for that amplitude) and a
**PipeWire 1.4.2** with `pipewire-pulse` (detected as `PipeWire 1.4.2` from the
`PulseAudio (on PipeWire 1.4.2)` banner, module created and unloaded, source
advertised as an ordinary `PipeWire` source). Audio *flowing through* a PipeWire
source could not be tested in that sandbox because it has no session manager to
link streams to devices; the identical capture path is covered by the PulseAudio
run.

One bug that only a real server could find: `pactl` splits module arguments on
spaces and has no quoting syntax, so `device.description=WoMic-gui (phone
microphone)` makes `module-alsa-source` fail with "Failed to parse module
arguments". The description is space-free for that reason.

That last row is why the troubleshooting table warns about pyenv-style interpreters, and
why the CI workflow runs 3.10 in a real `xvfb-run` job where the distro `python3-tk` is
installed.

### Continuous integration

`contrib/github-workflow-tests.yml` runs the unit tests and the GUI smoke test on
Python 3.10/3.12/3.13 under `xvfb-run`. It ships as a template rather than in place
because pushing `.github/workflows/` needs a token with the `workflow` scope:

```console
$ mkdir -p .github/workflows
$ cp contrib/github-workflow-tests.yml .github/workflows/tests.yml
$ gh auth refresh -s workflow        # one-time, then:
$ git add .github && git commit -m "ci: tests" && git push
```

## Layout

```
womic_gui/
  validation.py   IPv4 / Bluetooth / port parsing with actionable errors
  config.py       XDG settings file, written atomically, corruption-tolerant
  discovery.py    client lookup, download + version probe, /proc/asound, system report
  sound.py        PipeWire/PulseAudio: detection, module-alsa-source, sources, parec
  audio.py        ALSA device discovery, arecord/parec/aplay, RMS/dBFS/peak analysis
  client.py       process manager: validated argv, streamed log, /proc scan, signals,
                  known-message diagnosis
  app.py          the Tkinter window (Tk touched from the main thread only)
  __main__.py     CLI: --check, --devices, --virtual-mic, --connect, GUI by default
bin/womic-gui     run from a checkout     install.sh   per-user install
scripts/gui_smoke.py  headless GUI smoke test (and screenshots)
```

Nothing outside the standard library is required, and the core modules never touch Tk,
a display or a sound card — which is why they are testable anywhere.

## Notes and limitations

* Not affiliated with wolicheng.com. The WO Mic client is their software; this project
  only starts it, watches it and prepares the environment. Client downloads come from
  their official URL over HTTPS and are rejected unless the payload is a real ELF
  binary.
* Wi-Fi and Bluetooth only — the Linux client documents no USB transport.
* `snd-aloop` is an ALSA module; under PipeWire the Loopback card shows up as an ALSA
  device and can be selected as usual.
* There is no automatic phone discovery: the app shows the IP, and you type it here.
* Loading kernel modules needs root, so that one action will show your desktop's
  authentication dialog. Without `pkexec`/`sudo`/`doas`, the GUI tells you the command
  to run yourself.
* MIT licensed (see `LICENSE`).
