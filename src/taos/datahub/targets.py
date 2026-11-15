"""Himpunan seri yang dijaga hub, ditentukan config operator (bukan agent/LLM).

Venue yang dihitung: spot, tanpa chain DEX, bursa Binance (atau tanpa nama bursa: runtime juga
jatuh ke Binance untuk itu, lihat `spot_public_source`). Data hub = pasar SUNGGUHAN Binance walau
profilnya testnet: testnet hanya menyalin pasar dengan likuiditas dan wick palsu, sedangkan
backtest dan belajar butuh riwayat nyata.
"""

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from taos.config.loader import ConfigError, load_config
from taos.config.profile import taos_home
from taos.config.schema import TaosConfig, VenueConfig
from taos.datahub.names import DEFAULT_TIMEFRAMES, SOURCE_BINANCE

_log = logging.getLogger("taos.datahub")
_SPOT_SYMBOL = re.compile(r"[A-Z0-9]{1,20}/[A-Z0-9]{1,20}")


@dataclass(frozen=True)
class Target:
    source: str
    symbol: str
    timeframes: tuple[str, ...]


DEFAULT_TARGET = Target(SOURCE_BINANCE, "BTC/USDT", DEFAULT_TIMEFRAMES)


def is_binance_family(venue: VenueConfig) -> bool:
    return (
        venue.type in ("paper", "ccxt")
        and venue.market == "spot"
        and venue.chain is None
        and (venue.exchange or SOURCE_BINANCE) == SOURCE_BINANCE
    )


def targets_for_config(config: TaosConfig) -> tuple[Target, ...]:
    symbols = {
        symbol
        for name, venue in config.venues.items()
        if is_binance_family(venue)
        for symbol in config.risk.allowlist.get(name, ())
        if _SPOT_SYMBOL.fullmatch(symbol)
    }
    symbols.update(config.datahub.extra_symbols)
    timeframes = tuple(config.datahub.timeframes)
    return tuple(Target(SOURCE_BINANCE, s, timeframes) for s in sorted(symbols))


def targets_for_home(home: Path | None = None) -> tuple[Target, ...]:
    """Gabungan target semua profil di `TAOS_HOME` (CLI); kosong sama sekali = bawaan aman."""
    root = (home or taos_home()) / "profiles"
    merged: dict[str, set[str]] = {}
    try:
        profiles = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        profiles = []
    for profile in profiles:
        try:
            config = load_config(profile / "config.yaml")
        except (ConfigError, OSError) as exc:
            _log.warning(
                "data hub: profile %s config skipped (%s)", profile.name, type(exc).__name__
            )
            continue
        for target in targets_for_config(config):
            merged.setdefault(target.symbol, set()).update(target.timeframes)
    if not merged:
        return (DEFAULT_TARGET,)
    order = {tf: i for i, tf in enumerate(DEFAULT_TIMEFRAMES)}
    return tuple(
        Target(SOURCE_BINANCE, symbol, tuple(sorted(tfs, key=lambda t: order.get(t, len(order)))))
        for symbol, tfs in sorted(merged.items())
    )
