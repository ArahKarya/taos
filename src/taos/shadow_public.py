"""Shadow tanpa akun untuk CEX data-publik (B50: Indodax, Tokocrypto).

Shadow Binance membaca akun live. Untuk exchange di katalog `public_cex` belum ada adapter akun
(menunggu akun dan kunci API operator), jadi shadow di sini memakai data pasar publik bursa itu dan
akun simulasi seharga `equity_allocation`. Intent tetap melewati Risk Engine -> OMS, dan
`ShadowVenue.place` tidak pernah mengirim apa pun: tidak ada jalur ke bursa sama sekali.
`live_micro`/`live` ditolak dengan pesan jelas.
"""

from collections.abc import Callable
from datetime import datetime

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.marketdata.public_cex import PublicCex
from taos.marketdata.source import MarketDataSource
from taos.runtime import AssemblySpec, RuntimeConfigError, TradingRuntime, assemble_runtime
from taos.venues.base import VenueCapabilities
from taos.venues.paper import PaperVenue
from taos.venues.shadow import ShadowVenue

_BPS = 10_000


def refuse_live_orders(cex: PublicCex, mode: str) -> None:
    if mode != "shadow":
        raise RuntimeConfigError(
            f"{cex.label} has no live order adapter yet (B50: it waits for an account and API"
            f" keys); mode {mode!r} is refused. Use mode paper (type: paper, exchange:"
            f" {cex.exchange}) or shadow"
        )


def build_public_shadow(  # noqa: PLR0913 - keyword-only, injeksi test
    paths: ProfilePaths,
    config: TaosConfig,
    name: str,
    cex: PublicCex,
    *,
    source: MarketDataSource | None,
    clock: Callable[[], datetime],
    with_cache: bool,
    reconcile_on_start: bool,
) -> tuple[TradingRuntime, str]:
    refuse_live_orders(cex, config.mode)
    venue_config = config.venues[name]
    market = source or cex.build(venue_config.base_url, clock)
    connection = db.open_database(paths.trades_db, "trades", check_same_thread=False)
    try:
        paper = PaperVenue(
            name, market, connection,
            capabilities=VenueCapabilities(native_stop=cex.native_stop),
            fee_bps=cex.fee_bps, clock=clock,
        )  # fmt: skip
        paper.seed_balance(config.base_currency, config.equity_allocation)
        runtime = assemble_runtime(
            paths,
            config,
            AssemblySpec(name, ShadowVenue(paper), "paper", cex.fee_bps / _BPS, market, connection),
            clock=clock,
            with_cache=with_cache,
            reconcile_on_start=reconcile_on_start,
        )
    except BaseException:
        connection.close()
        raise
    note = (
        f"account-less shadow on {cex.label} public data: no account adapter yet (B50),"
        f" balances simulated from equity_allocation {config.equity_allocation}"
        f" {config.base_currency}"
    )
    return runtime, note
