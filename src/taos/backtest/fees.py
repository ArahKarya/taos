"""Fee bawaan harness backtest dari venue paper profil (F8).

Tanpa `--fee-bps`, sweep dan walk-forward memakai fee yang sama dengan `taos run` untuk venue paper
profil: fee taker bursa spot dari tabel B50, perps Hyperliquid, atau estimasi DEX. Angka dan asalnya
dicetak di kepala laporan agar biaya yang diasumsikan selalu terlihat.
"""

from decimal import Decimal

from taos.backtest.harness_results import EXPLICIT_FEE
from taos.config.schema import TaosConfig
from taos.marketdata.exchanges import spot_exchange
from taos.runtime import paper_fee_bps, paper_venue_name

__all__ = ["EXPLICIT_FEE", "default_fee"]


def default_fee(config: TaosConfig) -> tuple[Decimal, str]:
    """(fee bps, asal) untuk venue paper profil."""
    name = paper_venue_name(config)
    venue = config.venues[name]
    if venue.chain is not None:
        kind = f"DEX {venue.chain} pool+network estimate"
    elif venue.market == "perp":
        kind = "Hyperliquid perps taker"
    else:
        entry = spot_exchange(venue.exchange)
        label = entry.label if entry is not None else str(venue.exchange)
        kind = f"{label} spot taker"
    return paper_fee_bps(venue), f"venue default ({name}: {kind})"
