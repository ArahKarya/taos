"""`taos doctor` untuk bursa data-publik saja (Bybit, OKX, Indodax, Tokocrypto; B50).

Offline: profil `live_micro`/`live` di bursa tanpa adapter live ditandai gagal. `--live`: endpoint
publik bisa dijangkau dan setiap simbol allowlist ada di bursa (aturan pasar terbaca). Blokir
jaringan (B19) dilaporkan apa adanya; perbaikannya urusan operator. Indodax dan Tokocrypto adalah
bursa Indonesia: jalur jaringan dan kepatuhan regulasi tanggung jawab operator.
"""

from collections.abc import Callable
from decimal import Decimal

from taos.config.schema import TaosConfig, VenueConfig
from taos.doctor_types import CheckResult
from taos.domain.money_format import price_for
from taos.domain.types import MarketRules
from taos.marketdata.exchanges import LIVE_ADAPTER_MISSING, public_only_exchanges, spot_exchange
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
        entry = spot_exchange(venue.exchange)
        url = venue.base_url or (entry.default_base_url if entry else "") or "the exchange"
        label = f"{name}:public ({venue.exchange})"
        results.append(_check_venue(label, source, symbols, url))
    return tuple(results)


def _check_venue(
    label: str, source: MarketDataSource, symbols: tuple[str, ...], url: str
) -> CheckResult:
    if not symbols:
        return CheckResult(label, "warn", "no allowlisted symbols to check",
                           "add symbols under risk.allowlist")  # fmt: skip
    found: list[str] = []
    try:
        quote = source.quote(symbols[0])
        for symbol in symbols:
            rules = source.market_rules(symbol)
            found.append(_rules_text(symbol, rules))
    except MarketDataError as exc:
        fix = f"check the network path to {url} (B19)" if not exc.transient else "retry"
        return CheckResult(label, "fail", str(exc), fix)
    bid, ask = (_price(value, symbols[0]) for value in (quote.bid, quote.ask))
    detail = f"reachable, {symbols[0]} bid {bid} ask {ask}; " + "; ".join(found)
    return CheckResult(label, "ok", detail)


def _price(value: Decimal, symbol: str) -> str:
    # Pasangan IDR: angka besar dengan pemisah ribuan; lainnya apa adanya.
    return price_for(value, symbol) or str(value)


def _rules_text(symbol: str, rules: MarketRules) -> str:
    tick, minimum = _price(rules.tick_size, symbol), _price(rules.min_notional, symbol)
    return f"{symbol} tick {tick} lot {rules.lot_size} min order {minimum} {rules.quote}"
