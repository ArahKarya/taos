"""Shadow tanpa akun untuk bursa yang baru punya data publik (Bybit, OKX, Indodax, Tokocrypto;
B50).

Shadow biasa (Binance) membaca saldo akun live. Tanpa akun dan kunci API itu tidak mungkin, jadi
di sini shadow = harga publik bursa yang sebenarnya + saldo simulasi `equity_allocation`, dan
`ShadowVenue` memastikan tidak ada order yang pernah dikirim atau terisi: yang diuji keputusan
strategi dan Risk Engine terhadap pasar nyata. `live_micro` ditolak karena adapter order live
belum ada.
"""

from collections.abc import Callable
from datetime import datetime

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.marketdata.exchanges import LIVE_ADAPTER_MISSING, PAPER_FEE_BPS, spot_exchange
from taos.marketdata.source import MarketDataSource
from taos.runtime import (
    AssemblySpec,
    RuntimeConfigError,
    TradingRuntime,
    assemble_runtime,
    spot_public_source,
)
from taos.venues.base import VenueCapabilities
from taos.venues.paper import PaperVenue
from taos.venues.shadow import ShadowVenue


def refuse_without_adapter(name: str, config: TaosConfig) -> None:
    """Mode selain shadow butuh adapter order live yang belum ada untuk bursa ini."""
    if config.mode == "shadow":
        return
    exchange = config.venues[name].exchange
    raise RuntimeConfigError(
        f"venue '{name}' ({exchange}) cannot run mode {config.mode}: {LIVE_ADAPTER_MISSING};"
        " use mode shadow or a paper profile"
    )


def build_public_shadow(  # noqa: PLR0913 - keyword-only, injeksi test
    paths: ProfilePaths,
    config: TaosConfig,
    name: str,
    *,
    source: MarketDataSource | None,
    clock: Callable[[], datetime],
    with_cache: bool,
    reconcile_on_start: bool,
) -> tuple[TradingRuntime, str]:
    refuse_without_adapter(name, config)
    venue_config = config.venues[name]
    entry = spot_exchange(venue_config.exchange)
    native = entry is not None and entry.native_stop
    fee_bps = entry.fee_bps if entry is not None else PAPER_FEE_BPS
    market = source or spot_public_source(venue_config, config.marketdata.base_url, clock=clock)
    connection = db.open_database(paths.trades_db, "trades", check_same_thread=False)
    try:
        simulated = PaperVenue(name, market, connection, capabilities=VenueCapabilities(
            native_stop=native), fee_bps=fee_bps, clock=clock)  # fmt: skip
        simulated.seed_balance(config.base_currency, config.equity_allocation)
        spec = AssemblySpec(name, ShadowVenue(simulated), "paper", fee_bps / 10_000,
                            market, connection)  # fmt: skip
        runtime = assemble_runtime(paths, config, spec, clock=clock, with_cache=with_cache,
                                   reconcile_on_start=reconcile_on_start)  # fmt: skip
    except BaseException:
        connection.close()
        raise
    note = (
        f"shadow without an account (B50): real {venue_config.exchange} public prices, simulated"
        f" balance {config.equity_allocation} {config.base_currency}; orders are never sent"
    )
    return runtime, note
