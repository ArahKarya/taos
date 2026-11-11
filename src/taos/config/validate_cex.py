"""Validasi venue CEX data-publik (B50: Indodax, Tokocrypto) dari katalog `public_cex`.

Exchange ini belum punya adapter order live, ber-quote IDR, dan (Indodax) dilayani lewat cache CDN
serta batas laju 180 permintaan/menit. Pelanggaran yang membuat profil salah unit atau membuat
stop guardian menutup posisi karena data CDN dianggap basi ditolak di sini, sebelum `taos run`.
"""

import math
from decimal import Decimal

from taos.config.schema import TaosConfig, VenueConfig
from taos.config.validate_types import ConfigIssue
from taos.marketdata.jupiter_budget import FRESHNESS_MARGIN_S, GUARDIAN_POLL_S
from taos.marketdata.public_cex import PublicCex, public_cex

_HUNDRED = Decimal(100)
LIVE_ORDER_MODES = frozenset({"live_micro", "live"})
# Sisa budget laju untuk book order, ATR, dan aturan pasar di luar dua feed harga.
RATE_BUDGET_SHARE = Decimal(2) / Decimal(3)
SECONDS_PER_MINUTE = 60


def check_public_cex(config: TaosConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    for name, venue in config.venues.items():
        cex = public_cex(venue.exchange)
        if cex is None:
            continue
        issues.extend(_shape(config, name, venue, cex))
        issues.extend(_currency(config, name, cex))
        issues.extend(_min_order(config, name, venue, cex))
        issues.extend(_rate_budget(config, name, cex))
        issues.extend(_freshness(config, cex))
    return issues


def _shape(config: TaosConfig, name: str, venue: VenueConfig, cex: PublicCex) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    if venue.market != "spot" or venue.chain is not None:
        issues.append(ConfigIssue(f"venues.{name}.market", f"{cex.label} is a spot venue;"
                                  " set market: spot without chain"))  # fmt: skip
    if venue.testnet:
        issues.append(ConfigIssue(f"venues.{name}.testnet", f"{cex.label} has no testnet"))
    if venue.type == "ccxt" and config.mode in LIVE_ORDER_MODES:
        issues.append(ConfigIssue(
            "mode",
            f"{cex.label} has no live order adapter yet (B50: it waits for an account and API"
            f" keys); use mode paper (type: paper, exchange: {cex.exchange}) or shadow",
        ))  # fmt: skip
    return issues


def _currency(config: TaosConfig, name: str, cex: PublicCex) -> list[ConfigIssue]:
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
    config: TaosConfig, name: str, venue: VenueConfig, cex: PublicCex
) -> list[ConfigIssue]:
    """Default USD-ish (equity 300) tidak masuk akal dalam IDR: order terbesar < minimum venue."""
    if venue.min_notional is not None or config.risk.max_order_pct <= 0:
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


def _rate_budget(config: TaosConfig, name: str, cex: PublicCex) -> list[ConfigIssue]:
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


def _freshness(config: TaosConfig, cex: PublicCex) -> list[ConfigIssue]:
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
