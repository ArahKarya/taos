"""Validasi venue CEX spot dari tabel `SPOT_EXCHANGES` (B50), dipakai bila barisnya menyebut:

- `quote_currency` (Indodax/Tokocrypto: IDR): profil dan allowlist harus ber-unit itu;
- `min_order_quote`: order terbesar harus mencapai minimum bursa (default USD-ish tak masuk akal);
- `rate_limit_per_min` (Indodax 180): feed harga + feed guardian harus muat;
- `cdn_max_age_s` (Indodax 30): R4 dan stop guardian tidak boleh menganggap data CDN basi.

Penolakan `live_micro`/`live` untuk bursa tanpa adapter ada di runtime (`live_public`) dan
`taos doctor`, sama untuk semua bursa data-publik.
"""

import math
from decimal import Decimal

from taos.config.issues import ConfigIssue
from taos.config.schema import TaosConfig, VenueConfig
from taos.marketdata.dex_budget import FRESHNESS_MARGIN_S, GUARDIAN_POLL_S
from taos.marketdata.exchanges import SPOT_EXCHANGES, SpotExchange

_HUNDRED = Decimal(100)
# Sisa budget laju untuk book order, ATR, dan aturan pasar di luar dua feed harga.
RATE_BUDGET_SHARE = Decimal(2) / Decimal(3)
SECONDS_PER_MINUTE = 60


def check_public_cex(config: TaosConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    for name, venue in config.venues.items():
        cex = SPOT_EXCHANGES.get(venue.exchange or "")
        if cex is None or venue.chain is not None:
            continue
        issues.extend(_shape(name, venue, cex))
        issues.extend(_currency(config, name, cex))
        issues.extend(_min_order(config, name, venue, cex))
        issues.extend(_rate_budget(config, name, cex))
        issues.extend(_freshness(config, cex))
    return issues


def _shape(name: str, venue: VenueConfig, cex: SpotExchange) -> list[ConfigIssue]:
    """Bursa rupiah: spot saja, tanpa testnet (Binance testnet tetap sah, jadi tidak umum)."""
    if cex.quote_currency is None:
        return []
    issues: list[ConfigIssue] = []
    if venue.market != "spot":
        issues.append(ConfigIssue(f"venues.{name}.market", f"{cex.label} is a spot venue;"
                                  " set market: spot"))  # fmt: skip
    if venue.testnet:
        issues.append(ConfigIssue(f"venues.{name}.testnet", f"{cex.label} has no testnet"))
    return issues


def _currency(config: TaosConfig, name: str, cex: SpotExchange) -> list[ConfigIssue]:
    if cex.quote_currency is None:
        return []
    issues: list[ConfigIssue] = []
    if config.base_currency != cex.quote_currency:
        reason = (
            f"a {cex.label} profile counts in {cex.quote_currency};"
            f" set base_currency: {cex.quote_currency} (got {config.base_currency})"
        )
        issues.append(ConfigIssue("base_currency", reason))
    suffix = f"/{cex.quote_currency}"
    wrong = [s for s in config.risk.allowlist.get(name, ()) if not s.endswith(suffix)]
    if wrong:
        issues.append(ConfigIssue(f"risk.allowlist.{name}", f"{cex.label} symbols must be quoted"
                                  f" in {cex.quote_currency} (BASE{suffix}); got"
                                  f" {', '.join(wrong)}"))  # fmt: skip
    return issues


def _min_order(
    config: TaosConfig, name: str, venue: VenueConfig, cex: SpotExchange
) -> list[ConfigIssue]:
    """Default USD-ish (equity 300) tidak masuk akal dalam IDR: order terbesar < minimum venue."""
    if cex.min_order_quote is None or venue.min_notional is not None:
        return []
    if config.risk.max_order_pct <= 0:
        return []  # min_notional eksplisit diperiksa validasi umum
    largest = config.equity_allocation * config.risk.max_order_pct / _HUNDRED
    if largest >= cex.min_order_quote:
        return []
    needed = cex.min_order_quote * _HUNDRED / config.risk.max_order_pct
    return [ConfigIssue("equity_allocation", f"largest order equity_allocation x max_order_pct ="
                        f" {_plain(largest)} {config.base_currency} is below the {cex.label}"
                        f" minimum order {_plain(cex.min_order_quote)} {cex.quote_currency}"
                        f" (venues.{name}); minimum equity_allocation needed:"
                        f" {_plain(needed)}")]  # fmt: skip


def _rate_budget(config: TaosConfig, name: str, cex: SpotExchange) -> list[ConfigIssue]:
    if cex.rate_limit_per_min is None:
        return []
    symbols = max(len(config.risk.allowlist.get(name, ())), 1)
    per_symbol = math.ceil(SECONDS_PER_MINUTE / config.marketdata.poll_interval_s) + math.ceil(
        SECONDS_PER_MINUTE / GUARDIAN_POLL_S
    )
    needed = symbols * per_symbol
    budget = int(cex.rate_limit_per_min * RATE_BUDGET_SHARE)
    if needed <= budget:
        return []
    return [ConfigIssue(f"risk.allowlist.{name}", f"price and guardian feeds need {needed}"
                        f" requests/min for {symbols} symbol(s); {cex.label} allows"
                        f" {cex.rate_limit_per_min}/min per IP and TAOS keeps {budget} for feeds"
                        " (fewer symbols or a larger marketdata.poll_interval_s)")]  # fmt: skip


def _freshness(config: TaosConfig, cex: SpotExchange) -> list[ConfigIssue]:
    """Data CDN boleh setua `cdn_max_age_s`: R4 dan guardian tidak boleh menganggapnya basi."""
    if cex.cdn_max_age_s == 0:
        return []
    risk, issues = config.risk, list[ConfigIssue]()
    need_age = cex.cdn_max_age_s + config.marketdata.poll_interval_s + FRESHNESS_MARGIN_S
    if risk.max_price_age_s < need_age:
        issues.append(ConfigIssue("risk.max_price_age_s", f"{cex.label} serves prices from a CDN"
                                  f" cache up to {cex.cdn_max_age_s} s old; set max_price_age_s"
                                  f" >= {need_age} (got {risk.max_price_age_s})"))  # fmt: skip
    need_guard = cex.cdn_max_age_s + GUARDIAN_POLL_S + FRESHNESS_MARGIN_S
    if risk.stop_attach_timeout_s < need_guard:
        reason = (
            "the stop guardian closes a position when its feed is older than"
            f" stop_attach_timeout_s; with {cex.label}'s {cex.cdn_max_age_s} s CDN cache set it"
            f" >= {need_guard} (got {risk.stop_attach_timeout_s})"
        )
        issues.append(ConfigIssue("risk.stop_attach_timeout_s", reason))
    return issues


def _plain(value: Decimal) -> str:
    return format(value.normalize(), ",f")
