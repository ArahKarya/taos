"""`taos doctor` untuk bursa data-publik saja (Bybit, OKX; B50).

Offline: profil `live_micro`/`live` di bursa tanpa adapter live ditandai gagal. `--live`: endpoint
publik bisa dijangkau dan setiap simbol allowlist ada di bursa (aturan pasar terbaca). Blokir
jaringan (B19) dilaporkan apa adanya; perbaikannya urusan operator.
"""

from collections.abc import Callable

from taos.config.schema import TaosConfig, VenueConfig
from taos.doctor_types import CheckResult
from taos.marketdata.exchanges import LIVE_ADAPTER_MISSING, public_only_exchanges
from taos.marketdata.source import MarketDataError, MarketDataSource
from taos.runtime import spot_public_source

PublicFactory = Callable[[VenueConfig, str | None], MarketDataSource]


def default_public_factory(venue: VenueConfig, base_url: str | None) -> MarketDataSource:
    return spot_public_source(venue, base_url)


def public_venues(config: TaosConfig) -> dict[str, VenueConfig]:
    only = public_only_exchanges()
    return {name: v for name, v in config.venues.items() if v.exchange in only}


def check_public_offline(config: TaosConfig | None) -> tuple[CheckResult, ...]:
    if config is None or config.mode in {"paper", "shadow"}:
        return ()
    return tuple(
        CheckResult(
            f"{name}:live_adapter",
            "fail",
            f"{venue.exchange}: {LIVE_ADAPTER_MISSING}",
            "use mode shadow (public data, orders never sent) or a paper profile",
        )
        for name, venue in public_venues(config).items()
        if venue.type == "ccxt"
    )


def check_public_live(config: TaosConfig, factory: PublicFactory) -> tuple[CheckResult, ...]:
    results: list[CheckResult] = []
    for name, venue in public_venues(config).items():
        source = factory(venue, config.marketdata.base_url)
        symbols = tuple(config.risk.allowlist.get(name, ()))
        results.append(_check_venue(f"{name}:public ({venue.exchange})", source, symbols))
    return tuple(results)


def _check_venue(label: str, source: MarketDataSource, symbols: tuple[str, ...]) -> CheckResult:
    if not symbols:
        return CheckResult(label, "warn", "no allowlisted symbols to check",
                           "add symbols under risk.allowlist")  # fmt: skip
    found: list[str] = []
    try:
        quote = source.quote(symbols[0])
        for symbol in symbols:
            rules = source.market_rules(symbol)
            found.append(f"{symbol} tick {rules.tick_size} lot {rules.lot_size}")
    except MarketDataError as exc:
        fix = "check the network path to the exchange (B19)" if not exc.transient else "retry"
        return CheckResult(label, "fail", str(exc), fix)
    detail = f"reachable, {symbols[0]} bid {quote.bid} ask {quote.ask}; " + "; ".join(found)
    return CheckResult(label, "ok", detail)
