"""Health check riset offline untuk `taos doctor` (docs/06 R15, R20): tanpa jaringan.

Status diturunkan dari kebutuhan saluran (modul, kunci) dan state lokal (jeda, cooldown).
Terpasang atau punya kunci TIDAK sama dengan terverifikasi; cek langsung belum dijalankan di sini.
"""

import importlib.util
import time
from dataclasses import dataclass

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.research.browser.launch import find_chromium
from taos.research.channel import Channel
from taos.research.service import STATE_FILE, build_channels
from taos.research.state import HealthState, Pause


@dataclass(frozen=True)
class ChannelStatus:
    channel: str
    status: str  # "ready", "needs_setup", "cooldown", "degraded"
    detail: str


def channel_statuses(
    paths: ProfilePaths, config: TaosConfig, secrets: frozenset[str]
) -> list[ChannelStatus]:
    state = HealthState(paths.root / STATE_FILE)
    snapshot = state.snapshot()
    now = time.time()
    return [_status(ch, secrets, snapshot, now) for ch in build_channels(config)]


def _status(
    channel: Channel, secrets: frozenset[str], snapshot: dict[str, dict[str, Pause]], now: float
) -> ChannelStatus:
    missing: list[str] = []
    if channel.requires_module and importlib.util.find_spec(channel.requires_module) is None:
        missing.append(f"python package {channel.requires_module} (uv sync --extra youtube)")
    missing.extend(sorted(channel.requires_secrets - secrets))
    chromium = _text(channel.extra.get("chromium_path"))
    if channel.name == "browser" and find_chromium(chromium) is None:
        missing.append("chromium (install it or set research.browser.chromium_path)")
    if channel.name == "web" and any(a.name == "search" for a in channel.actions):
        missing.extend(sorted(channel.optional_secrets - secrets))
    if missing:
        return ChannelStatus(channel.name, "needs_setup", "missing " + ", ".join(missing))
    cooldown = snapshot["cooldowns"].get(channel.name)
    if cooldown is not None:
        left = max(0, int(cooldown.until - now))
        return ChannelStatus(channel.name, "cooldown", f"rate limited; {left}s left")
    paused = sorted(
        k.split("/", 1)[1] for k in snapshot["pauses"] if k.startswith(channel.name + "/")
    )
    if paused:
        return ChannelStatus(channel.name, "degraded", "paused backends: " + ", ".join(paused))
    extras = sorted(channel.optional_secrets & secrets)
    note = f" (using {', '.join(extras)})" if extras else ""
    return ChannelStatus(channel.name, "ready", f"configured{note}; not live-checked")


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None
