"""Persistent user settings, stored as JSON under the XDG config directory."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import APP_ID

MAX_RECENT_HOSTS = 8


def config_dir() -> Path:
    """``$XDG_CONFIG_HOME/womic-gui`` (falling back to ``~/.config/womic-gui``)."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return Path(base) / APP_ID


def config_path() -> Path:
    return config_dir() / "config.json"


def default_record_dir() -> Path:
    return Path(os.path.expanduser("~")) / "Music" / "womic-recordings"


@dataclass
class Settings:
    """Everything the GUI remembers between runs."""

    transport: str = "Wifi"
    wifi_host: str = ""
    bt_address: str = ""
    client_path: str = ""
    control_port: int = 8125
    media_port: int = 41925
    audio_device: str = ""
    record_seconds: int = 8
    record_dir: str = field(default_factory=lambda: str(default_record_dir()))
    auto_load_module: bool = True
    auto_scroll: bool = True
    extract_and_run: bool = False
    set_default_source: bool = True
    use_virtual_source: bool = True
    use_native: bool = True
    geometry: str = ""
    recent_hosts: list[str] = field(default_factory=list)

    # ---------------------------------------------------------------- dicts
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Settings":
        """Build settings from untrusted JSON, ignoring junk instead of failing."""
        known = {f for f in cls.__dataclass_fields__}
        data = {k: v for k, v in (raw or {}).items() if k in known}

        settings = cls()
        for key, value in data.items():
            current = getattr(settings, key)
            if isinstance(current, bool):
                setattr(settings, key, bool(value))
            elif isinstance(current, int) and not isinstance(current, bool):
                try:
                    setattr(settings, key, int(value))
                except (TypeError, ValueError):
                    pass
            elif isinstance(current, str):
                setattr(settings, key, str(value))
            elif isinstance(current, list):
                if isinstance(value, list):
                    setattr(settings, key, [str(item) for item in value])
        if settings.transport not in ("Wifi", "Bluetooth"):
            settings.transport = "Wifi"
        settings.recent_hosts = settings.recent_hosts[:MAX_RECENT_HOSTS]
        return settings

    # ------------------------------------------------------------ widget bits
    @property
    def record_path(self) -> Path:
        return Path(os.path.expanduser(self.record_dir or str(default_record_dir())))

    def target(self) -> str:
        return self.wifi_host if self.transport == "Wifi" else self.bt_address

    def push_recent_host(self, host: str) -> None:
        """Remember a target, most recent first, without duplicates."""
        host = (host or "").strip()
        if not host:
            return
        self.recent_hosts = [host] + [h for h in self.recent_hosts if h != host]
        del self.recent_hosts[MAX_RECENT_HOSTS:]

    # ----------------------------------------------------------- persistence
    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or config_path()
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError):
            # A corrupt config must never stop the GUI from starting.
            return cls()
        if not isinstance(raw, dict):
            return cls()
        return cls.from_dict(raw)

    def save(self, path: Path | None = None) -> Path:
        """Atomically write the settings file, creating directories as needed."""
        path = Path(path) if path else config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return path
