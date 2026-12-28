"""Settings read from the environment."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from .voice import DEFAULT_ENGINE, MIN_SPEED

# The most Sebastian may spend on model calls in one calendar month.
# Configuration may lower this figure. It can never raise it.
MONTHLY_CAP_USD = Decimal("5")
NANO = 1_000_000_000

REPO_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    pass


def default_store() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "sebastian" / "store"


def cap_from(value: str | None) -> int:
    """Return the monthly cap in nano-USD, never above MONTHLY_CAP_USD."""
    cap = MONTHLY_CAP_USD
    if value:
        try:
            cap = Decimal(value)
        except InvalidOperation as exc:
            raise ConfigError("SEBASTIAN_MONTHLY_CAP_USD must be a number") from exc
        if not cap.is_finite() or cap < 0:
            raise ConfigError("SEBASTIAN_MONTHLY_CAP_USD must be zero or more")
        cap = min(cap, MONTHLY_CAP_USD)
    return int(cap * NANO)


def check_store_location(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if (REPO_ROOT / ".git").exists() and resolved.is_relative_to(REPO_ROOT):
        raise ConfigError("SEBASTIAN_STORE must be outside the code checkout")
    return resolved


@dataclass(frozen=True)
class Config:
    store: Path
    api_key: str = field(default="", repr=False)
    model_backend: str = "near"
    port: int = 8765
    brief_time: time = time(7, 0)
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("Australia/Melbourne"))
    cap_nano: int = int(MONTHLY_CAP_USD * NANO)
    tailscale_user: str = ""
    voice_engine: str = ""
    voice_url: str = "http://127.0.0.1:8766"
    voice_name: str = ""
    voice_dir: Path = field(default_factory=lambda: default_store().parent / "voice")
    voice_key: str = field(default="", repr=False)
    voice_min_speed: float = MIN_SPEED
    voice_clone: str = ""
    listen_engine: str = ""
    listen_dir: Path = field(default_factory=lambda: default_store().parent / "listen" / "vosk-model-small-en-us-0.15")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Config":
        env = dict(os.environ if env is None else env)

        def get(name: str, default: str = "") -> str:
            return (env.get(name) or default).strip()

        backend = get("SEBASTIAN_MODEL", "near")
        if backend not in ("near", "mock"):
            raise ConfigError("SEBASTIAN_MODEL must be 'near' or 'mock'")
        try:
            port = int(get("SEBASTIAN_PORT", "8765"))
            hour, minute = (int(part) for part in get("SEBASTIAN_BRIEF_TIME", "07:00").split(":"))
            brief_time = time(hour, minute)
            zone = ZoneInfo(get("SEBASTIAN_TIMEZONE", "Australia/Melbourne"))
            min_speed = float(get("SEBASTIAN_VOICE_MIN_SPEED", str(MIN_SPEED)))
        except (ValueError, KeyError) as exc:
            raise ConfigError(f"Invalid setting: {exc}") from exc
        if not math.isfinite(min_speed) or min_speed < 0:
            raise ConfigError("SEBASTIAN_VOICE_MIN_SPEED must be zero or more")
        if not 1 <= port <= 65535:
            raise ConfigError("SEBASTIAN_PORT is out of range")

        voice_engine = get("SEBASTIAN_VOICE", "off").lower()
        if voice_engine in ("off", "0", "false", "no"):
            voice_engine = ""
        elif voice_engine in ("on", "1", "true", "yes"):
            voice_engine = DEFAULT_ENGINE

        listen_engine = get("SEBASTIAN_LISTEN", "off").lower()
        if listen_engine in ("off", "0", "false", "no", ""):
            listen_engine = ""
        elif listen_engine in ("on", "1", "true", "yes"):
            listen_engine = "vosk"
        elif listen_engine not in ("vosk", "mock"):
            raise ConfigError("SEBASTIAN_LISTEN must be 'vosk', 'mock' or 'off'")

        return cls(
            store=check_store_location(Path(get("SEBASTIAN_STORE") or default_store())),
            api_key=get("NEAR_AI_API_KEY"),
            model_backend=backend,
            port=port,
            brief_time=brief_time,
            timezone=zone,
            cap_nano=cap_from(get("SEBASTIAN_MONTHLY_CAP_USD")),
            tailscale_user=get("SEBASTIAN_TAILSCALE_USER"),
            voice_engine=voice_engine,
            voice_url=get("SEBASTIAN_VOICE_URL", "http://127.0.0.1:8766"),
            voice_name=get("SEBASTIAN_VOICE_NAME"),
            voice_dir=Path(get("SEBASTIAN_VOICE_DIR") or default_store().parent / "voice").expanduser(),
            voice_key=get("SEBASTIAN_VOICE_KEY"),
            voice_min_speed=min_speed,
            voice_clone=get("SEBASTIAN_VOICE_CLONE"),
            listen_engine=listen_engine,
            listen_dir=Path(
                get("SEBASTIAN_LISTEN_DIR") or default_store().parent / "listen" / "vosk-model-small-en-us-0.15"
            ).expanduser(),
        )
