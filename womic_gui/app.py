"""The Tkinter desktop window.

Design rules that keep this file honest:

* Tk is only ever touched from the main thread.  Every slow operation (system
  probe, download, connect, disconnect, audio test) runs in a daemon thread and
  reports back through a queue that the main loop drains with ``after()``.
* Nothing here knows how the WO Mic client works: it calls the pure functions in
  :mod:`womic_gui.client`, :mod:`womic_gui.audio` and
  :mod:`womic_gui.discovery`, so behaviour is covered by the unit tests.
* Failures are shown in the log pane with an actionable hint, never silently
  swallowed and never a bare traceback dialog.
"""

from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import APP_NAME, __version__, audio, client, config, discovery, sound, validation

STATUS_IDLE = "idle"
STATUS_CONNECTING = "connecting"
STATUS_CONNECTED = "connected"
STATUS_ERROR = "error"

PILL_COLOURS = {
    STATUS_IDLE: "#5c6b7a",
    STATUS_CONNECTING: "#b7791f",
    STATUS_CONNECTED: "#2f855a",
    STATUS_ERROR: "#c53030",
}

LOG_TAGS = {
    "info": {"foreground": "#1a202c"},
    "muted": {"foreground": "#718096"},
    "good": {"foreground": "#276749"},
    "warn": {"foreground": "#b7791f"},
    "error": {"foreground": "#c53030"},
    "client": {"foreground": "#2b6cb0"},
}

#: How many lines of client output to keep for exit diagnosis.
CLIENT_TAIL_LINES = 24


#: Tokens used to deduplicate hints: one problem gets explained once.
_HINT_TOKENS = ("snd-aloop", "fuse", "loopback", "busy", "transport", "port")


def _hint_key(text: str) -> str:
    """A coarse topic key for a hint, so near-duplicates collapse."""
    lowered = (text or "").lower()
    for token in _HINT_TOKENS:
        if token in lowered:
            return token
    return lowered[:48]


def explain_client_exit(code: int | None, tail: str) -> str:
    """Turn a client exit into an actionable hint (empty string = nothing to add).

    The real client checks ALSA before anything else and exits with status 2 and
    "Please first load ALSA snd-aloop." when the loopback card is missing - it
    will not even try to reach the phone.  Verified against
    micclient-x86_64.AppImage (2021 build).
    """
    text = (tail or "").lower()
    if "snd-aloop" in text or "cannot get card index for loopback" in text:
        return (
            "The client refuses to start until the snd-aloop card exists: click "
            "'Load snd-aloop' (or run `sudo modprobe snd-aloop`), then Connect again."
        )
    if code == 2:
        return (
            "Exit code 2 usually means the ALSA loopback device is missing - "
            "see the system check panel."
        )
    if code in (126, 127):
        return (
            "Could not execute the client: check the executable bit and, on systems "
            "without FUSE, tick 'Extract & run'."
        )
    return ""


class WoMicGui:
    """The whole window."""

    POLL_MS = 120
    TICK_MS = 1000

    def __init__(self, root: tk.Tk, settings: config.Settings | None = None) -> None:
        self.root = root
        self.settings = settings or config.Settings.load()
        self.queue: queue.Queue[tuple] = queue.Queue()
        self.instance: client.WoMicClient | None = None
        self.report: discovery.SystemReport | None = None
        self.last_recording: Path | None = None
        self._client_tail: deque[str] = deque(maxlen=CLIENT_TAIL_LINES)
        self._busy: set[str] = set()
        self._check_rows: list[tk.Widget] = []
        self._download_active = False
        self._seen_noise: set[str] = set()
        self._seen_hints: set[str] = set()
        self.stack: sound.Stack | None = None
        self.virtual_source: sound.Source | None = None
        self.mode = "loopback"
        self.mode_note = ""
        self._source_state = ""

        root.title(f"{APP_NAME} {__version__} - WO Mic for Linux")
        root.minsize(940, 680)
        if self.settings.geometry:
            root.geometry(self.settings.geometry)
        else:
            root.geometry("1040x780")

        self._build_vars()
        self._build_menu()
        self._build_layout()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        if self.settings.geometry:
            root.geometry(self.settings.geometry)
        else:
            # Size to the content instead of guessing: a fixed default clipped
            # the audio panel as soon as a row was added to it.
            root.update_idletasks()
            # Tk's requested height ignores the level label growing a line later,
            # so leave a margin: a window that is slightly too tall is harmless,
            # one that clips the meter is not.
            height = max(720, min(root.winfo_reqheight() + 40, 1040))
            root.geometry(f"{max(1040, root.winfo_reqwidth())}x{height}")

        self.log(f"{APP_NAME} {__version__} - WO Mic for Linux", "muted")
        self.log("Tip: start the WO Mic app on the phone, pick Wi-Fi or Bluetooth, "
                 "then connect here.", "muted")
        self.refresh_checks()
        self.root.after(self.POLL_MS, self._drain)

    # ------------------------------------------------------------------ state
    def _build_vars(self) -> None:
        s = self.settings
        self.var_transport = tk.StringVar(value=s.transport)
        self.var_target = tk.StringVar(value=s.target())
        self.var_client = tk.StringVar(value=s.client_path)
        self.var_status = tk.StringVar(value="Idle")
        self.var_device = tk.StringVar(value=s.audio_device or audio.DOC_DEVICE)
        self.var_seconds = tk.IntVar(value=max(1, min(60, s.record_seconds)))
        self.var_extract = tk.BooleanVar(value=s.extract_and_run)
        self.var_autoscroll = tk.BooleanVar(value=s.auto_scroll)
        self.var_level = tk.StringVar(value="no sample yet")
        self.var_target_hint = tk.StringVar(value="")
        self.var_service_port = tk.StringVar(value=str(s.control_port))
        self.var_media_port = tk.StringVar(value=str(s.media_port))
        self.var_server = tk.StringVar(value="detecting...")
        self.var_set_default = tk.BooleanVar(value=s.set_default_source)
        self.var_use_source = tk.BooleanVar(value=s.use_virtual_source)
        self.var_native = tk.BooleanVar(value=s.use_native)

    # ------------------------------------------------------------------- menu
    def _build_menu(self) -> None:
        menubar = tk.Menu(self.root)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Save log as...", command=self.save_log)
        file_menu.add_command(label="Open settings folder", command=self.open_config_dir)
        file_menu.add_separator()
        file_menu.add_command(label="Quit", command=self.on_close)
        menubar.add_cascade(label="File", menu=file_menu)

        tools_menu = tk.Menu(menubar, tearoff=0)
        tools_menu.add_command(label="Re-run system check", command=self.refresh_checks)
        tools_menu.add_command(label="Load snd-aloop module", command=self.load_module)
        tools_menu.add_command(label="Download WO Mic client",
                               command=self.download_client)
        tools_menu.add_separator()
        tools_menu.add_command(label="Locate client binary...",
                               command=self.browse_client)
        menubar.add_cascade(label="Tools", menu=tools_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="WO Mic Linux instructions",
                              command=lambda: webbrowser.open(discovery.DOCS_URL))
        help_menu.add_command(label="About", command=self.about)
        menubar.add_cascade(label="Help", menu=help_menu)

        self.root.config(menu=menubar)

    # ----------------------------------------------------------------- layout
    def _build_layout(self) -> None:
        self._build_header()

        body = ttk.Frame(self.root, padding=(10, 6))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=0, minsize=430)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)

        self._build_connection(left)
        self._build_checks(left)
        self._build_log(right)
        self._build_audio(body)

    def _build_header(self) -> None:
        header = tk.Frame(self.root, background="#1a202c")
        header.pack(fill="x")
        tk.Label(
            header,
            text="WO Mic for Linux",
            background="#1a202c",
            foreground="#f7fafc",
            font=("TkDefaultFont", 13, "bold"),
            padx=12,
            pady=8,
        ).pack(side="left")
        self.pill = tk.Label(
            header,
            textvariable=self.var_status,
            background=PILL_COLOURS[STATUS_IDLE],
            foreground="#ffffff",
            font=("TkDefaultFont", 10, "bold"),
            padx=14,
            pady=4,
        )
        self.pill.pack(side="right", padx=12, pady=8)

    def _build_connection(self, parent: tk.Widget) -> None:
        frame = ttk.LabelFrame(parent, text="1. Connection", padding=10)
        frame.pack(fill="x", pady=(0, 8))
        frame.columnconfigure(1, weight=1)

        radios = ttk.Frame(frame)
        radios.grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(
            radios, text="Wi-Fi", value="Wifi", variable=self.var_transport,
            command=self._on_transport_change,
        ).pack(side="left")
        ttk.Radiobutton(
            radios, text="Bluetooth", value="Bluetooth", variable=self.var_transport,
            command=self._on_transport_change,
        ).pack(side="left", padx=(12, 0))

        ttk.Label(frame, text="Target:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.combo_target = ttk.Combobox(
            frame, textvariable=self.var_target, values=self.settings.recent_hosts
        )
        self.combo_target.grid(row=1, column=1, columnspan=2, sticky="ew", pady=(8, 0))
        self.var_target.trace_add("write", lambda *_: self._update_target_hint())

        ttk.Label(frame, textvariable=self.var_target_hint, foreground="#4a5568").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(2, 0)
        )

        ttk.Label(frame, text="Client binary:").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.entry_client = ttk.Entry(frame, textvariable=self.var_client)
        self.entry_client.grid(row=3, column=1, sticky="ew", pady=(8, 0))
        ttk.Button(frame, text="Browse...", command=self.browse_client, width=10).grid(
            row=3, column=2, sticky="e", pady=(8, 0), padx=(6, 0)
        )

        extras = ttk.Frame(frame)
        extras.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        ttk.Checkbutton(
            extras, text="Extract && run (use when AppImage/FUSE fails)",
            variable=self.var_extract,
        ).pack(side="left")

        ports = ttk.Frame(frame)
        ports.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Label(ports, text="Ports -s / -m:").pack(side="left")
        ttk.Entry(ports, textvariable=self.var_service_port, width=7).pack(
            side="left", padx=(6, 0)
        )
        ttk.Entry(ports, textvariable=self.var_media_port, width=7).pack(
            side="left", padx=(4, 0)
        )
        ttk.Label(ports, text="default 8125 / 41925", foreground="#718096").pack(
            side="left", padx=(6, 0)
        )

        buttons = ttk.Frame(frame)
        buttons.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.btn_connect = ttk.Button(buttons, text="Connect", command=self.connect)
        self.btn_connect.pack(side="left")
        self.btn_disconnect = ttk.Button(
            buttons, text="Disconnect", command=self.disconnect, state="disabled"
        )
        self.btn_disconnect.pack(side="left", padx=(6, 0))
        ttk.Button(buttons, text="Check phone", command=self.check_phone).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(buttons, text="Download client", command=self.download_client).pack(
            side="left", padx=(6, 0)
        )

        self._update_target_hint()

    def _build_checks(self, parent: tk.Widget) -> None:
        frame = ttk.LabelFrame(parent, text="2. System check", padding=10)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        # Scrollable: a machine with many problems must never push the rest of
        # the window (the audio panel!) off the bottom of the screen.
        canvas = tk.Canvas(frame, highlightthickness=0, borderwidth=0, height=170)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self.checks_frame = ttk.Frame(canvas)
        window_id = canvas.create_window((0, 0), window=self.checks_frame, anchor="nw")

        def on_inner_configure(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def on_canvas_configure(event) -> None:
            canvas.itemconfigure(window_id, width=event.width)

        def on_wheel(event) -> None:
            step = -1 if getattr(event, "num", 0) == 4 else 1 if getattr(event, "num", 0) == 5 else (
                -1 if getattr(event, "delta", 0) > 0 else 1
            )
            canvas.yview_scroll(step, "units")

        self.checks_frame.bind("<Configure>", on_inner_configure)
        canvas.bind("<Configure>", on_canvas_configure)
        for widget in (canvas, self.checks_frame):
            for sequence in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
                widget.bind(sequence, on_wheel)
        self._checks_canvas = canvas

        buttons = ttk.Frame(frame)
        buttons.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(buttons, text="Re-run check", command=self.refresh_checks).pack(side="left")
        self.btn_module = ttk.Button(
            buttons, text="Load snd-aloop", command=self.load_module
        )
        self.btn_module.pack(side="left", padx=(6, 0))

    def _build_log(self, parent: tk.Widget) -> None:
        frame = ttk.LabelFrame(parent, text="Log", padding=10)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

        self.log_widget = ScrolledText(
            frame, wrap="word", height=20, state="disabled",
            font="TkFixedFont", background="#ffffff",
        )
        self.log_widget.grid(row=0, column=0, sticky="nsew")
        for tag, options in LOG_TAGS.items():
            self.log_widget.tag_configure(tag, **options)

        buttons = ttk.Frame(frame)
        buttons.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(buttons, text="Copy", command=self.copy_log, width=8).pack(side="left")
        ttk.Button(buttons, text="Save as...", command=self.save_log, width=10).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(buttons, text="Clear", command=self.clear_log, width=8).pack(
            side="left", padx=(6, 0)
        )
        ttk.Checkbutton(buttons, text="Auto-scroll", variable=self.var_autoscroll).pack(
            side="right"
        )

    def _build_audio(self, parent: tk.Widget) -> None:
        frame = ttk.LabelFrame(parent, text="3. Virtual microphone test", padding=10)
        frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 10))
        frame.columnconfigure(1, weight=1)

        server_row = ttk.Frame(frame)
        server_row.grid(row=0, column=0, columnspan=5, sticky="ew")
        ttk.Label(server_row, text="Sound server:").pack(side="left")
        ttk.Label(server_row, textvariable=self.var_server, foreground="#2d3748").pack(
            side="left", padx=(6, 0)
        )
        self.btn_create_mic = ttk.Button(
            server_row, text="Create virtual mic", command=self.create_virtual_mic,
            state="disabled",
        )
        self.btn_create_mic.pack(side="right")
        self.btn_remove_mic = ttk.Button(
            server_row, text="Remove", command=self.remove_virtual_mic, state="disabled",
            width=9,
        )
        self.btn_remove_mic.pack(side="right", padx=(6, 0))
        ttk.Checkbutton(
            server_row, text="make it the default input", variable=self.var_set_default
        ).pack(side="right", padx=(0, 10))

        self.chk_native = ttk.Checkbutton(
            frame,
            text="Feed PipeWire/PulseAudio directly - no snd-aloop kernel module",
            variable=self.var_native,
            command=self.on_native_toggle,
        )
        self.chk_native.grid(row=1, column=0, columnspan=5, sticky="w", pady=(6, 0))

        self.lbl_device = ttk.Label(frame, text="ALSA device:")
        self.lbl_device.grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.combo_device = ttk.Combobox(
            frame, textvariable=self.var_device, values=audio.device_choices([])
        )
        self.combo_device.grid(row=2, column=1, sticky="ew", padx=(6, 12), pady=(8, 0))

        ttk.Label(frame, text="Seconds:").grid(row=2, column=2, sticky="w", pady=(8, 0))
        ttk.Spinbox(frame, from_=1, to=60, textvariable=self.var_seconds, width=5).grid(
            row=2, column=3, sticky="w", padx=(6, 12), pady=(8, 0)
        )

        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=4, sticky="e", pady=(8, 0))
        self.btn_record = ttk.Button(buttons, text="Record test", command=self.record_test)
        self.btn_record.pack(side="left")
        self.btn_play = ttk.Button(
            buttons, text="Play", command=self.play_test, state="disabled"
        )
        self.btn_play.pack(side="left", padx=(6, 0))
        ttk.Button(buttons, text="Open folder", command=self.open_recordings).pack(
            side="left", padx=(6, 0)
        )

        ttk.Checkbutton(
            frame,
            text="Record from the virtual source (what applications actually hear)",
            variable=self.var_use_source,
        ).grid(row=3, column=0, columnspan=5, sticky="w", pady=(6, 0))

        ttk.Label(
            frame, textvariable=self.var_level, font="TkFixedFont", justify="left",
            wraplength=980,
        ).grid(row=4, column=0, columnspan=5, sticky="w", pady=(8, 0))

    # ------------------------------------------------------- sound-server glue
    def on_native_toggle(self) -> None:
        """Switch between the native (PipeWire/PulseAudio) and snd-aloop paths."""
        self.settings.use_native = self.var_native.get()
        try:
            self.settings.save()
        except OSError as exc:  # pragma: no cover - disk trouble
            self.log(f"could not save settings: {exc}", "warn")
        if self.var_native.get():
            self.log("native audio path enabled: the client is fed straight into "
                     "PipeWire/PulseAudio, no kernel module", "muted")
        else:
            self.log("native audio path disabled: the snd-aloop card is used", "muted")
        self._refresh_sound()

    def _refresh_sound(self, stack: sound.Stack | None = None) -> None:
        """Update the sound-server row, the audio mode and whether a mic exists."""
        self.stack = stack or sound.detect()
        native_ok, native_why = sound.native_ready(self.stack.pactl)
        self.mode_note = native_why
        self.mode = "native" if (native_ok and self.var_native.get()) else "loopback"

        if self.mode == "native":
            self.var_server.set(f"{self.stack.label} - native path, no snd-aloop")
        elif not self.stack.has_server:
            self.var_server.set(self.stack.label)
        elif native_ok:
            self.var_server.set(f"{self.stack.label} - snd-aloop path")
        else:
            self.var_server.set(f"{self.stack.label} - snd-aloop path ({native_why})")

        # The native switch is only meaningful when the native path can work.
        self.chk_native.configure(state="normal" if native_ok else "disabled")
        native = self.mode == "native"
        self.combo_device.configure(state="disabled" if native else "normal")
        if native:
            self.lbl_device.configure(text="ALSA device:", foreground="#a0aec0")
        else:
            self.lbl_device.configure(text="ALSA device:", foreground="")

        can_audio = self.stack.has_server and bool(self.stack.pactl)
        self.btn_create_mic.configure(state="normal" if can_audio else "disabled")

        source = None
        if can_audio:
            try:
                if native:
                    source = sound.native_source(sound.NATIVE_SINK, self.stack.pactl)
                else:
                    source = sound.find_source(sound.SOURCE_NAME, self.stack.pactl)
            except Exception:  # noqa: BLE001 - a vanished server must not crash the UI
                source = None
        self.virtual_source = source

        state = f"{self.mode}:{'present' if source else 'absent'}"
        if state != self._source_state:
            if source:
                self.log(
                    f"virtual mic ready: {source.name} ({source.label}) - select it as the "
                    "microphone in the app you want to use",
                    "good",
                )
                self.btn_remove_mic.configure(state="normal")
                self.var_use_source.set(True)
            else:
                self.btn_remove_mic.configure(state="disabled")
                if native:
                    self.log(
                        f"no '{sound.NATIVE_SINK}' sink yet - Connect creates it "
                        "automatically (or click Create virtual mic).",
                        "muted",
                    )
                elif self.stack.kind == sound.ALSA_ONLY:
                    self.log(
                        "No PipeWire/PulseAudio server: applications use the ALSA "
                        "loopback device directly, no bridge needed.",
                        "muted",
                    )
            self._source_state = state
        elif not source:
            self.btn_remove_mic.configure(state="disabled")

    def create_virtual_mic(self) -> None:
        """Create the microphone: a native sink, or a bridge from the loopback card."""
        if self.mode == "native":
            self._create_native_mic()
        else:
            self._create_loopback_mic()

    def _create_native_mic(self) -> None:
        """Create the null sink the client's redirected audio lands in."""
        if not (self.stack and self.stack.has_server and self.stack.pactl):
            messagebox.showinfo(
                APP_NAME,
                "No PipeWire/PulseAudio server is running, so there is nothing to "
                "carry the audio.",
            )
            return
        pactl = self.stack.pactl
        if sound.sink_exists(sound.NATIVE_SINK, pactl):
            self.log(
                f"the '{sound.NATIVE_SINK}' sink already exists - nothing to do.", "muted"
            )
            self._refresh_sound()
            return
        set_default = self.var_set_default.get()
        self._set_busy("mic", True, self.btn_create_mic, "Creating...")

        def work() -> tuple[int, str, str | None]:
            module_id, command = sound.create_native_sink(pactl=pactl)
            note = None
            if set_default:
                try:
                    note = sound.set_default_source(sound.monitor_source(), pactl)
                except RuntimeError as exc:
                    note = f"could not set the default input: {exc}"
            return module_id, command, note

        def done(result: tuple[int, str, str | None]) -> None:
            module_id, command, note = result
            self._set_busy("mic", False, self.btn_create_mic, restore="Create virtual mic")
            self.log(f"$ {command}", "muted")
            self.log(
                f"virtual mic ready (module {module_id}): '{sound.monitor_source()}' "
                f"carries whatever the client plays into the '{sound.NATIVE_SINK}' sink - "
                "pick it as the microphone in every application.",
                "good",
            )
            if note:
                self.log(note, "muted")
            self._refresh_sound()

        self._worker(work, done=done)

    def _create_loopback_mic(self) -> None:
        """Bridge the ALSA loopback into PipeWire/PulseAudio as a real source."""
        device = self.var_device.get().strip()
        if not device:
            messagebox.showerror(APP_NAME, "Pick an ALSA device first (the loopback).")
            return
        if not (self.stack and self.stack.has_server and self.stack.pactl):
            messagebox.showinfo(
                APP_NAME,
                "No PipeWire/PulseAudio server is running, so there is nothing to "
                "bridge: applications can capture from the ALSA device directly.",
            )
            return
        pactl = self.stack.pactl
        set_default = self.var_set_default.get()
        self._set_busy("mic", True, self.btn_create_mic, "Creating...")

        def work() -> tuple[int, str, str | None]:
            module_id, command = sound.load_virtual_mic(device, pactl)
            note = None
            if set_default:
                try:
                    note = sound.set_default_source(sound.SOURCE_NAME, pactl)
                except RuntimeError as exc:
                    note = f"could not set the default input: {exc}"
            return module_id, command, note

        def done(result: tuple[int, str, str | None]) -> None:
            module_id, command, note = result
            self._set_busy("mic", False, self.btn_create_mic, restore="Create virtual mic")
            self.log(f"$ {command}", "muted")
            self.log(
                f"virtual mic created (module {module_id}); it now appears as "
                f"'{sound.SOURCE_DESCRIPTION}' in every application.",
                "good",
            )
            if note:
                self.log(note, "muted")
            self._refresh_sound()

        self._worker(work, done=done)

    def remove_virtual_mic(self) -> None:
        if not (self.stack and self.stack.pactl):
            return
        pactl = self.stack.pactl
        native = self.mode == "native"

        def work() -> str:
            if native:
                module = sound.find_module_for_sink(sound.NATIVE_SINK, pactl)
                if module is None:
                    raise client.ClientError(
                        f"no module-null-sink for {sound.NATIVE_SINK} is loaded any more"
                    )
            else:
                module = sound.find_module_for_source(sound.SOURCE_NAME, pactl)
                if module is None:
                    raise client.ClientError(
                        "no module-alsa-source for womic_gui is loaded any more"
                    )
            return sound.unload_module(module.index, pactl)

        def done(note: str) -> None:
            self.log(note, "good")
            self._refresh_sound()

        self._worker(work, done=done)

    # ------------------------------------------------------------------ utils
    def log(self, text: str, tag: str = "info") -> None:
        """Append one line to the log pane (main thread only)."""
        stamp = time.strftime("%H:%M:%S")
        self.log_widget.configure(state="normal")
        self.log_widget.insert("end", f"[{stamp}] {text}\n", tag)
        if self.var_autoscroll.get():
            self.log_widget.see("end")
        self.log_widget.configure(state="disabled")

    def set_status(self, text: str, level: str = STATUS_IDLE) -> None:
        self.var_status.set(text)
        self.pill.configure(background=PILL_COLOURS.get(level, PILL_COLOURS[STATUS_IDLE]))

    def _post(self, kind: str, *payload) -> None:
        self.queue.put((kind, *payload))

    def _drain(self) -> None:
        try:
            while True:
                kind, *payload = self.queue.get_nowait()
                if kind == "log":
                    self.log(payload[0], payload[1] if len(payload) > 1 else "info")
                elif kind == "status":
                    self.set_status(payload[0], payload[1])
                elif kind == "checks":
                    self._render_checks(payload[0])
                elif kind == "call":
                    callback, result = payload
                    if isinstance(result, Exception):
                        self._handle_worker_error(callback, result)
                    else:
                        callback(result)
                elif kind == "clientevent":
                    self._handle_client_line(payload[0])
                elif kind == "hint":
                    self._show_hint(payload[0], "error")
                elif kind == "busy":
                    self._set_busy(*payload)
        except queue.Empty:
            pass
        self.root.after(self.POLL_MS, self._drain)

    def _handle_worker_error(self, callback, error: Exception) -> None:
        """Report a background failure and put the widgets back in a usable state."""
        name = getattr(callback, "__name__", "task")
        if name.startswith("<"):
            name = type(error).__name__
        self.log(f"{name}: {error}", "error")
        if isinstance(error, (client.ClientError, validation.ValidationError)):
            self.log("See the hint above; nothing else was changed.", "muted")
        self.set_status("Error", STATUS_ERROR)
        # Idempotent reset: a failed task must never leave a button stuck on
        # "...ing" or block the next attempt.
        self._set_busy("connect", False, self.btn_connect, restore="Connect")
        self._set_busy("record", False, self.btn_record, restore="Record test")
        self._download_active = False

    def _worker(self, fn, *args, done=None, **kwargs) -> None:
        """Run *fn* off the main thread and post its result back."""

        def run() -> None:
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - reported, never lost
                self._post("call", done or fn, exc)
                return
            if done is not None:
                self._post("call", done, result)

        threading.Thread(target=run, name=getattr(fn, "__name__", "worker"), daemon=True).start()

    def _handle_client_line(self, line: str) -> None:
        """Log one client line, explaining the ones we recognise (main thread).

        The real client prints alsa-lib noise and then a single actionable
        sentence ("Please first load ALSA snd-aloop."), so the explanation is
        worth more than the raw stream.  The last lines are also kept so the
        exit can be diagnosed with context.
        """
        self._client_tail.append(line)
        diagnosis = client.diagnose(line)
        if diagnosis is not None:
            if diagnosis.level == "muted":
                key = line.strip()
                if key in self._seen_noise:
                    return
                self._seen_noise.add(key)
                self.log(line, "muted")
                return
            level = "error" if diagnosis.level == "error" else "warn"
            self._show_hint(diagnosis.hint, level)
        self.log(line, "client")

    def _show_hint(self, text: str, level: str = "warn") -> None:
        """Log an actionable hint once per topic, however often it appears."""
        if not text:
            return
        key = _hint_key(text)
        if key in self._seen_hints:
            return
        self._seen_hints.add(key)
        self.log(text, level)

    def _set_busy(self, key: str, busy: bool, widget=None, text: str = "", restore: str = "") -> None:
        """Disable a button while its task runs and restore its label afterwards."""
        if busy:
            self._busy.add(key)
            if widget is not None:
                options: dict[str, str] = {"state": "disabled"}
                if text:
                    options["text"] = text
                widget.configure(**options)
        else:
            self._busy.discard(key)
            if widget is not None and widget.winfo_exists():
                options = {"state": "normal"}
                if restore:
                    options["text"] = restore
                widget.configure(**options)

    def _update_target_hint(self) -> None:
        if self.var_transport.get() == "Wifi":
            hint = "IP shown in the WO Mic app, e.g. 192.168.1.42 (TCP 8125 / UDP 41925)"
        else:
            hint = "Bluetooth address of the phone, e.g. 1A:2B:3C:4D:5E:6F"
        try:
            self.var_target_hint.set(hint)
        except tk.TclError:  # pragma: no cover - widget already gone
            pass

    def _on_transport_change(self) -> None:
        self.var_transport.set(validation.transport_label(self.var_transport.get()))
        self.var_target.set(
            self.settings.wifi_host
            if self.var_transport.get() == "Wifi"
            else self.settings.bt_address
        )
        self._update_target_hint()

    def _remember_target(self) -> None:
        target = self.var_target.get().strip()
        if self.var_transport.get() == "Wifi":
            self.settings.wifi_host = target
        else:
            self.settings.bt_address = target
        self.settings.transport = self.var_transport.get()
        self.settings.push_recent_host(target)
        self.combo_target.configure(values=self.settings.recent_hosts)

    # ---------------------------------------------------------------- actions
    def refresh_checks(self, *_args) -> None:
        self.log("Scanning the system...", "muted")
        # Read the widget here: Tk must only be touched from the main thread,
        # and this closure runs in a worker.
        client_path = self.var_client.get() or None

        def probe():
            report = discovery.system_report(client_path=client_path)
            stack = sound.detect()
            # Compiling the redirection shim takes a moment, so do it here in the
            # worker - Connect then finds it cached and never stalls the UI.
            try:
                sound.build_shim()
            except RuntimeError:
                pass
            return report, stack

        self._worker(probe, done=self._on_report)

    def _on_report(self, payload) -> None:
        report, stack = payload
        self.report = report
        self._render_checks(report)
        self.settings.client_path = self.var_client.get()
        found = discovery.find_client_binary(self.var_client.get() or None)
        if found and not self.var_client.get():
            self.var_client.set(str(found))
            self.settings.client_path = str(found)
        devices = audio.list_capture_devices()
        choices = audio.device_choices(devices)
        current = self.var_device.get().strip()
        if current and current not in choices:
            # A device the user typed (e.g. one defined in ~/.asoundrc, or a
            # plughw alias) must survive the refresh - never silently replace it.
            choices.insert(0, current)
        self.combo_device.configure(values=choices)
        if not current:
            self.var_device.set(choices[0])
        for check in report.checks:
            if check.level == discovery.LEVEL_FAIL:
                self.log(f"{check.name}: {check.detail}", "error")
                if check.hint:
                    self.log(f"  -> {check.hint}", "muted")
            elif check.level == discovery.LEVEL_WARN:
                self.log(f"{check.name}: {check.detail}", "warn")
        self.log(
            "System check finished: "
            + ("all good" if report.ok else f"{len(report.critical_failures)} blocking issue(s)"),
            "good" if report.ok else "warn",
        )
        self._refresh_sound(stack)
        # The module button only means something on the snd-aloop path.
        self.btn_module.configure(
            state="disabled"
            if (discovery.loopback_loaded() or self.mode == "native")
            else "normal"
        )

    def _render_checks(self, report: discovery.SystemReport) -> None:
        for widget in self._check_rows:
            widget.destroy()
        self._check_rows.clear()
        # Plain words, not unicode marks: font coverage for ✓/✗ varies wildly and
        # a missing glyph renders as a giant tofu box.
        marks = {discovery.LEVEL_OK: "ok", discovery.LEVEL_WARN: "warn", discovery.LEVEL_FAIL: "fail"}
        colours = {
            discovery.LEVEL_OK: "#276749",
            discovery.LEVEL_WARN: "#b7791f",
            discovery.LEVEL_FAIL: "#c53030",
        }
        for check in report.checks:
            row = ttk.Frame(self.checks_frame)
            row.pack(fill="x", anchor="w", pady=1)
            ttk.Label(
                row, text=marks[check.level], width=5, anchor="w",
                foreground=colours[check.level], font=("TkDefaultFont", 9, "bold"),
            ).pack(side="left", anchor="n")
            text = ttk.Frame(row)
            text.pack(side="left", fill="x", expand=True)
            ttk.Label(text, text=check.name, font=("TkDefaultFont", 10, "bold")).pack(
                side="left"
            )
            ttk.Label(text, text=f"  {check.detail}", foreground=colours[check.level]).pack(
                side="left", anchor="w"
            )
            self._check_rows.append(row)
            if check.hint and check.level != discovery.LEVEL_OK:
                hint = ttk.Label(
                    self.checks_frame, text=f"       {check.hint}", foreground="#718096",
                    wraplength=390, justify="left",
                )
                hint.pack(fill="x", anchor="w")
                self._check_rows.append(hint)

    def browse_client(self) -> None:
        path = filedialog.askopenfilename(
            title="Select the WO Mic client (micclient-x86_64.AppImage)",
            initialdir=str(Path(self.settings.client_path).parent if self.settings.client_path else Path.home()),
            filetypes=[("AppImage", "*.AppImage"), ("All files", "*")],
        )
        if path:
            self.var_client.set(path)
            self.settings.client_path = path
            self.refresh_checks()

    def download_client(self) -> None:
        if self._download_active:
            return
        default_dir = Path.home() / "Downloads"
        directory = filedialog.askdirectory(
            title="Where should the WO Mic client be saved?",
            initialdir=str(default_dir if default_dir.is_dir() else Path.home()),
        )
        if not directory:
            return
        dest = Path(directory) / discovery.CLIENT_FILENAME
        if dest.exists() and not messagebox.askyesno(
            "Overwrite?", f"{dest} exists already. Download it again?"
        ):
            return
        self._download_active = True
        self.log(f"Downloading {discovery.CLIENT_FILENAME} from wolicheng.com ...", "muted")
        self.set_status("Downloading", STATUS_CONNECTING)

        def report(read: int, total: int) -> None:
            if total:
                self._post("status", f"Downloading {read * 100 // total}%", STATUS_CONNECTING)

        def done(path: Path) -> None:
            self._download_active = False
            self.log(f"Saved {path} ({discovery.format_bytes(path.stat().st_size)})", "good")
            self.var_client.set(str(path))
            self.settings.client_path = str(path)
            self.set_status("Idle", STATUS_IDLE)
            self.refresh_checks()

        self._worker(discovery.download_client, dest, progress=report, done=done)

    def load_module(self) -> None:
        self.log("Loading the snd-aloop kernel module (needs root)...", "muted")
        self._worker(self._run_modprobe, done=self._on_module_loaded)

    @staticmethod
    def _run_modprobe() -> str:
        """Try every non-interactive privilege helper, then report what happened."""
        command = ["modprobe", discovery.LOOPBACK_MODULE]
        attempts: list[str] = []
        for helper in ("pkexec", "sudo", "doas"):
            if not discovery.find_tool(helper):
                continue
            argv = [helper, *command]
            if helper == "sudo":
                argv = ["sudo", "-n", *command]  # never hang on a password prompt
            code, out = discovery.run_quiet(argv, timeout=60)
            attempts.append(f"{helper}: exit {code} {out}".strip())
            if code == 0 and discovery.loopback_loaded():
                return attempts[-1]
        code, out = discovery.run_quiet(command, timeout=20)
        attempts.append(f"modprobe: exit {code} {out}".strip())
        if code == 0 and discovery.loopback_loaded():
            return attempts[-1]
        raise client.ClientError(
            "could not load snd-aloop - run 'sudo modprobe snd-aloop' in a terminal "
            "and click Re-run check. Attempts: " + "; ".join(attempts)
        )

    def _on_module_loaded(self, note: str) -> None:
        self.log(f"snd-aloop: {note}", "good")
        self.refresh_checks()

    def check_phone(self) -> None:
        transport = validation.transport_label(self.var_transport.get())
        try:
            target = validation.validate_endpoint(self.var_target.get(), transport)
        except validation.ValidationError as exc:
            messagebox.showerror("Invalid target", str(exc))
            self.log(str(exc), "error")
            return
        if transport != validation.WIFI:
            self.log("Bluetooth pairing is handled by the OS - use 'Connect' to test it.",
                     "muted")
            return
        try:
            port = validation.validate_port(self.var_service_port.get(), name="service port")
        except validation.ValidationError as exc:
            self.log(f"{exc} Using the default {self.settings.control_port}.", "warn")
            port = self.settings.control_port
        self.log(f"Probing {target}:{port} ...", "muted")

        def done(result: tuple[bool, str]) -> None:
            ok, message = result
            self.log(message, "good" if ok else "warn")
            if not ok:
                self.log(
                    "Phone unreachable: check that the WO Mic app's Wi-Fi server is "
                    "running, that phone and PC are on the same network, and that the "
                    "firewall allows TCP 8125 + UDP 41925.",
                    "muted",
                )

        self._worker(discovery.probe_tcp, target, port, done=done)

    def connect(self) -> None:
        if self.instance and self.instance.is_running:
            messagebox.showinfo(APP_NAME, "Already connected. Use Disconnect first.")
            return
        transport = validation.transport_label(self.var_transport.get())
        try:
            target = validation.validate_endpoint(self.var_target.get(), transport)
            service_port = validation.validate_port(
                self.var_service_port.get(), name="service port"
            )
            media_port = validation.validate_port(
                self.var_media_port.get(), name="media port"
            )
        except validation.ValidationError as exc:
            messagebox.showerror("Invalid connection", str(exc))
            self.log(str(exc), "error")
            self.set_status("Error", STATUS_ERROR)
            return

        binary = discovery.find_client_binary(self.var_client.get() or None)
        if binary is None:
            self.log("WO Mic client not found. Use 'Download client' first.", "error")
            self.set_status("Error", STATUS_ERROR)
            return
        self.var_client.set(str(binary))
        self._remember_target()
        self.settings.control_port = service_port
        self.settings.media_port = media_port
        self._seen_noise.clear()
        self._seen_hints.clear()
        self._client_tail.clear()

        self.set_status("Connecting", STATUS_CONNECTING)
        self._set_busy("connect", True, self.btn_connect, "Connecting...")
        try:
            extra_env = self._prepare_audio_path()
        except client.ClientError as exc:
            self.log(f"native audio path failed: {exc}", "error")
            self.log(
                "Untick 'Feed PipeWire/PulseAudio directly' to use the snd-aloop card "
                "instead.", "muted",
            )
            self.set_status("Error", STATUS_ERROR)
            self._set_busy("connect", False, self.btn_connect, restore="Connect")
            return
        self._worker(
            client.WoMicClient,
            binary,
            transport,
            target,
            on_output=self._on_client_line,
            on_exit=self._on_client_exit,
            extract_and_run=self.var_extract.get(),
            service_port=service_port,
            media_port=media_port,
            extra_env=extra_env,
            done=self._start_instance,
        )

    def _prepare_audio_path(self) -> dict[str, str] | None:
        """Native mode: make sure the sink exists and return the client's environment.

        Returns ``None`` on the snd-aloop path, and raises
        :class:`client.ClientError` when the native path cannot be prepared.
        """
        if self.mode != "native" or self.stack is None:
            return None
        pactl = self.stack.pactl
        try:
            if not sound.sink_exists(sound.NATIVE_SINK, pactl):
                module_id, command = sound.create_native_sink(pactl=pactl)
                self.log(f"$ {command}", "muted")
                self.log(
                    f"created the '{sound.NATIVE_SINK}' sink (module {module_id})", "good"
                )
            extra_env = sound.native_env(stack_kind=self.stack.kind)
        except RuntimeError as exc:
            raise client.ClientError(str(exc)) from exc
        self.log(
            f"native path: the client's loopback device is redirected into "
            f"'{sound.NATIVE_SINK}' - applications record from "
            f"'{sound.monitor_source()}'.",
            "muted",
        )
        # The sink may have just been created: pick up its monitor source now so
        # 'Record test' can use it immediately.
        self._refresh_sound()
        return extra_env

    def _on_client_line(self, line: str) -> None:
        """Reader-thread callback: hand the line to the main thread."""
        self._post("clientevent", line)
    def _start_instance(self, instance: client.WoMicClient) -> None:
        self._set_busy("connect", False, self.btn_connect, restore="Connect")
        # One client at a time: two instances fight over the loopback device.
        stale = client.find_running_clients()
        if stale and messagebox.askyesno(
            APP_NAME,
            "Another WO Mic client is already running:\n\n"
            + "\n".join(str(entry) for entry in stale)
            + "\n\nStop it and continue?",
        ):
            for note in client.terminate_pids([entry.pid for entry in stale], grace=0.3):
                self.log(f"stopped other client: {note}", "warn")
        elif stale:
            self.log("Another client is running - leaving it alone, but both may misbehave.", "warn")

        for note in instance.preflight():
            self.log(note, "warn")
        self.log(f"Starting: {instance.command_line()}", "muted")
        try:
            pid = instance.start()
        except client.ClientError as exc:
            self.log(str(exc), "error")
            self.set_status("Error", STATUS_ERROR)
            return
        self.instance = instance
        self.log(f"Client running with pid {pid}.", "good")
        self.set_status("Connected 00:00", STATUS_CONNECTED)
        self.btn_disconnect.configure(state="normal")
        self._tick()
        try:
            self.settings.save()
        except OSError as exc:  # pragma: no cover - disk trouble
            self.log(f"could not save settings: {exc}", "warn")

    def _on_client_exit(self, code: int | None) -> None:
        tail = "\n".join(self._client_tail)
        self._post("log", f"Client exited with code {code}.", "warn" if code else "muted")
        hint = explain_client_exit(code, tail)
        if hint:
            # Posted as a hint so it is deduplicated against the per-line
            # diagnosis: the same problem must not be explained twice.
            self._post("hint", hint)
            self._post("call", self._recheck_after_failure, code)
        self._post("status", "Idle", STATUS_IDLE)
        self._post("call", self._after_exit, None)

    def _recheck_after_failure(self, _code=None) -> None:
        """A startup failure means the environment is the story - go look again."""
        self.log("Re-running the system check to explain the failure above.", "muted")
        self.refresh_checks()

    def _after_exit(self, _result) -> None:
        self.btn_disconnect.configure(state="normal" if self.instance and self.instance.is_running else "disabled")
        self._set_busy("connect", False, self.btn_connect, restore="Connect")

    def _tick(self) -> None:
        if not (self.instance and self.instance.is_running):
            return
        minutes, seconds = divmod(int(self.instance.uptime), 60)
        stamp = f"{minutes:02d}:{seconds:02d}"
        if discovery.loopback_loaded() or self.mode == "native":
            self.set_status(f"Connected {stamp}", STATUS_CONNECTED)
        else:
            # Connected but nothing can capture the audio yet - say so here
            # instead of showing a green light that means nothing.
            self.set_status(f"Connected {stamp} - no snd-aloop", STATUS_CONNECTING)
        self.root.after(self.TICK_MS, self._tick)

    def disconnect(self) -> None:
        if not (self.instance and self.instance.is_running):
            self.log("Nothing to disconnect.", "muted")
            self.btn_disconnect.configure(state="disabled")
            return
        self.set_status("Disconnecting", STATUS_CONNECTING)
        self._worker(self.instance.stop, log=lambda line: self._post("log", line, "muted"),
                     done=self._after_disconnect)

    def _after_disconnect(self, note: str) -> None:
        self.log(note, "good")
        self.set_status("Idle", STATUS_IDLE)
        self.btn_disconnect.configure(state="disabled")

    # ------------------------------------------------------------ audio panel
    def record_test(self) -> None:
        if self.mode == "native" and self.virtual_source is None:
            self.log(
                f"There is no '{sound.NATIVE_SINK}' sink yet - Connect creates it, or "
                "click 'Create virtual mic'. Nothing would be recorded.",
                "warn",
            )
            return
        device = self.var_device.get().strip()
        if not device and self.mode != "native":
            messagebox.showerror(APP_NAME, "Pick an ALSA device first.")
            return
        try:
            seconds = max(1, min(60, int(self.var_seconds.get())))
        except (tk.TclError, ValueError):
            seconds = self.settings.record_seconds
        out = self.settings.record_path / time.strftime("womic-%Y%m%d-%H%M%S.wav")
        self.settings.record_seconds = seconds
        self.var_seconds.set(seconds)
        source = None
        if self.var_use_source.get() and self.virtual_source is not None:
            source = self.virtual_source.name
        if source:
            self.log(f"Recording {seconds}s from the {source} source ...", "muted")
        else:
            self.log(f"Recording {seconds}s from {device} ...", "muted")
        self.set_status("Recording", STATUS_CONNECTING)
        self._set_busy("record", True, self.btn_record, "Recording...")

        def finished(result: tuple[bool, str, float], out: Path = out) -> None:
            self._on_recorded(result, out)

        self._worker(
            audio.record_test, out, device, seconds=seconds, source=source, done=finished
        )

    def _on_recorded(self, result: tuple[bool, str, float], out: Path) -> None:
        ok, message, rms = result
        self._set_busy("record", False, self.btn_record, restore="Record test")
        self.set_status("Idle", STATUS_IDLE)
        self.log(message, "good" if ok and rms > 0.0005 else "warn")
        if ok and out.exists():
            self.last_recording = out
            self.btn_play.configure(state="normal")
            peak = None
            try:
                rms, peak = audio.wav_rms(out)
            except (OSError, ValueError, audio.wave.Error):
                pass
            self.var_level.set(
                f"{audio.level_bar(rms)}  {audio.dbfs(rms):7.1f} dBFS  peak "
                f"{(peak or 0.0):.2f}  {audio.describe_level(rms, peak)}"
            )
        elif ok:
            self.var_level.set("the recording vanished before it could be analysed")
        else:
            self.var_level.set(f"failed: {message}")

    def play_test(self) -> None:
        aplay = discovery.find_tool("aplay")
        if not aplay:
            self.log("aplay not found - install alsa-utils to play the recording.", "warn")
            return
        if not (self.last_recording and self.last_recording.exists()):
            self.log("No recording to play yet.", "warn")
            return
        path = self.last_recording
        self.log(f"Playing {path.name} ...", "muted")

        def do_play() -> str:
            try:
                proc = subprocess.run(
                    audio.play_command(path, binary=aplay),
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                    timeout=120, check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise client.ClientError(f"aplay failed: {exc}") from exc
            if proc.returncode != 0:
                raise client.ClientError(f"aplay exited {proc.returncode}: {proc.stdout.strip()}")
            return f"played {path.name}"

        def played(note: str) -> None:
            self.log(note, "good")

        self._worker(do_play, done=played)

    def open_recordings(self) -> None:
        path = self.settings.record_path
        path.mkdir(parents=True, exist_ok=True)
        self._open_path(path, "recordings")

    def open_config_dir(self) -> None:
        self._open_path(config.config_dir(), "settings")

    def _open_path(self, path: Path, what: str) -> None:
        path.mkdir(parents=True, exist_ok=True)
        opener = discovery.find_tool("xdg-open")
        if opener and not os.environ.get("WOMIC_GUI_NO_OPEN"):

            def opened(result: tuple[int, str]) -> None:
                code, _out = result
                self.log(
                    f"opened {what}: {path}" if code == 0 else f"{what} folder: {path}",
                    "muted",
                )

            self._worker(discovery.run_quiet, [opener, str(path)], timeout=10.0, done=opened)
        else:
            self.log(f"{what} folder: {path}", "muted")

    # ------------------------------------------------------------------ misc
    def copy_log(self) -> None:
        text = self.log_widget.get("1.0", "end").strip()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.log("Log copied to the clipboard.", "muted")

    def save_log(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save log", defaultextension=".log",
            initialfile=time.strftime("womic-gui-%Y%m%d-%H%M%S.log"),
        )
        if not path:
            return
        Path(path).write_text(self.log_widget.get("1.0", "end"), encoding="utf-8")
        self.log(f"Log saved to {path}", "good")

    def clear_log(self) -> None:
        self.log_widget.configure(state="normal")
        self.log_widget.delete("1.0", "end")
        self.log_widget.configure(state="disabled")

    def about(self) -> None:
        messagebox.showinfo(
            f"About {APP_NAME}",
            f"{APP_NAME} {__version__}\n\n"
            "A desktop front-end for the WO Mic Linux client (AppImage).\n"
            "It does not contain or modify the client: it starts it with the right\n"
            "arguments, watches its output, prepares snd-aloop and verifies that the\n"
            "virtual microphone is really carrying audio.\n\n"
            f"WO Mic is by wolicheng.com - client docs:\n{discovery.DOCS_URL}\n\n"
            "MIT licensed. Not affiliated with wolicheng.com.",
        )

    def on_close(self) -> None:
        if self.instance and self.instance.is_running:
            if not messagebox.askyesno(APP_NAME, "The client is still connected. Disconnect and quit?"):
                return
            note = self.instance.stop()
            self.log(note, "muted")
        self.settings.geometry = self.root.geometry()
        self.settings.auto_scroll = self.var_autoscroll.get()
        self.settings.extract_and_run = self.var_extract.get()
        self.settings.set_default_source = self.var_set_default.get()
        self.settings.use_virtual_source = self.var_use_source.get()
        self.settings.use_native = self.var_native.get()
        self.settings.audio_device = self.var_device.get()
        self.settings.client_path = self.var_client.get()
        for var, field, label in (
            (self.var_service_port, "control_port", "service port"),
            (self.var_media_port, "media_port", "media port"),
        ):
            try:
                setattr(self.settings, field, validation.validate_port(var.get(), name=label))
            except validation.ValidationError:
                pass  # keep the last valid value
        self._remember_target()
        try:
            self.settings.save()
        except OSError as exc:  # pragma: no cover - disk trouble
            self.log(f"could not save settings: {exc}", "warn")
        self.root.destroy()


def run(settings: config.Settings | None = None) -> int:
    """Open the window.  Returns a process exit code."""
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(
            "Cannot open a window: "
            f"{exc}\n"
            "WoMic-gui needs a graphical session (DISPLAY/WAYLAND_DISPLAY).\n"
            "Use 'python -m womic_gui --check' for the headless system report.",
        )
        return 2
    WoMicGui(root, settings)
    root.mainloop()
    return 0
