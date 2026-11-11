"""`taos doctor` untuk CEX data-publik (B50: Indodax, Tokocrypto).

Offline: venue dikenali dan batasannya disebut (paper/shadow tanpa akun, belum ada order live).
`--live`: konektivitas data publik per simbol allowlist (quote + aturan pasar), tanpa kunci.
Ini bursa Indonesia: jalur jaringan dan kepatuhan regulasi adalah tanggung jawab operator; TAOS
hanya menyediakan base URL yang bisa diatur (`venues.<nama>.base_url`) dan cek ini.
"""

from collections.abc import Callable
from datetime import UTC, datetime

from taos.config.schema import TaosConfig, VenueConfig
from taos.doctor_types import CheckResult
from taos.domain.money_format import grouped
from taos.marketdata.public_cex import PublicCex, public_cex
from taos.marketdata.source import MarketDataError, MarketDataSource

CexSourceFactory = Callable[[PublicCex, VenueConfig], MarketDataSource]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def default_source(cex: PublicCex, venue: VenueConfig) -> MarketDataSource:
    return cex.build(venue.base_url, _utcnow)


def _venues(config: TaosConfig | None) -> dict[str, tuple[VenueConfig, PublicCex]]:
    if config is None:
        return {}
    found: dict[str, tuple[VenueConfig, PublicCex]] = {}
    for name, venue in config.venues.items():
        cex = public_cex(venue.exchange)
        if cex is not None:
            found[name] = (venue, cex)
    return found


def check_public_cex_offline(config: TaosConfig | None) -> list[CheckResult]:
    return [
        CheckResult(
            f"{name}:venue",
            "ok",
            f"{cex.label} public market data ({cex.quote_currency}); paper or account-less"
            " shadow only, live orders are not supported yet (B50)",
        )
        for name, (_venue, cex) in _venues(config).items()
    ]


def check_public_cex_live(
    config: TaosConfig, factory: CexSourceFactory = default_source
) -> list[CheckResult]:
    results: list[CheckResult] = []
    for name, (venue, cex) in _venues(config).items():
        symbols = config.risk.allowlist.get(name, ())
        if not symbols:
            fix = f"add symbols to risk.allowlist.{name}"
            results.append(CheckResult(f"{name}:data", "warn", "allowlist is empty", fix))
            continue
        source = factory(cex, venue)
        results.extend(_symbol_check(name, cex, venue, source, symbol) for symbol in symbols)
    return results


def _symbol_check(
    name: str, cex: PublicCex, venue: VenueConfig, source: MarketDataSource, symbol: str
) -> CheckResult:
    label = f"{name}:{symbol}"
    try:
        quote = source.quote(symbol)
        rules = source.market_rules(symbol)
    except (MarketDataError, ValueError) as exc:
        url = venue.base_url or cex.default_base_url
        fix = f"check the network path to {url} (or set venues.{name}.base_url)"
        return CheckResult(label, "fail", f"{cex.label} public data unavailable: {exc}", fix)
    unit = rules.quote
    detail = (
        f"bid {grouped(quote.bid)} / ask {grouped(quote.ask)} {unit} · tick"
        f" {grouped(rules.tick_size)} · min order {grouped(rules.min_notional)} {unit}"
    )
    return CheckResult(label, "ok", detail)
