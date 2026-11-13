"""Validasi kombinasi config (FR-CFG-05). Semua pelanggaran dikumpulkan sekaligus."""

from decimal import Decimal

from taos.config.autopilot_schema import check_autopilot
from taos.config.issues import ConfigIssue, plain
from taos.config.schema import MICRO_NOTIONAL_FLOOR, USD_BASES, TaosConfig
from taos.config.validate_cex import check_public_cex
from taos.config.validate_dex import check_dex

__all__ = ["HYPERLIQUID", "ConfigIssue", "validate_combinations"]

_HUNDRED = Decimal(100)
GUARDIAN_POLL_S = 1  # = taos.runtime_feeds.GUARDIAN_POLL_S (config tidak mengimpor runtime)
STREAM_FALLBACK_MARGIN_S = 2  # latensi REST + timestamp Binance beresolusi detik
HYPERLIQUID = "hyperliquid"
_RISK_PERCENT_FIELDS = (
    "max_order_pct",
    "max_asset_exposure_pct",
    "max_gross_exposure_pct",
    "max_risk_per_trade_pct",
    "daily_loss_pct",
    "max_drawdown_pct",
    "emergency_slippage_pct",
    "max_price_deviation_pct",
    "max_book_share_pct",
    "micro_asset_exposure_pct",
)


def validate_combinations(config: TaosConfig) -> list[ConfigIssue]:
    return [
        *_check_percentages(config),
        *_check_leverage(config),
        *_check_daily_loss(config),
        *_check_exposure(config),
        *_check_min_notional(config),
        *_check_mode_venues(config),
        *_check_hyperliquid(config),
        *_check_base_currency_limits(config),
        *check_dex(config),
        *check_public_cex(config),
        *_check_stream(config),
        *check_autopilot(config),
    ]


def _check_stream(config: TaosConfig) -> list[ConfigIssue]:
    """B51/M1: stream diam -> REST mengambil alih sebelum Risk Engine/guardian menganggap basi.

    Waktu terburuk sampai harga REST segar = basi stream + jeda poll feed itu (agent:
    `poll_interval_s`, guardian: 1 s) + margin latensi REST / timestamp detik.
    """
    marketdata = config.marketdata
    if marketdata.transport != "websocket":
        return []
    after = marketdata.stream_stale_after_s
    agent = after + max(marketdata.poll_interval_s, 1) + STREAM_FALLBACK_MARGIN_S
    guardian = after + GUARDIAN_POLL_S + STREAM_FALLBACK_MARGIN_S
    risk = config.risk
    if agent < risk.max_price_age_s and guardian < risk.stop_attach_timeout_s:
        return []
    return [
        ConfigIssue(
            "marketdata.stream_stale_after_s",
            f"stream_stale_after_s ({after}) + poll_interval_s ({marketdata.poll_interval_s})"
            f" + {STREAM_FALLBACK_MARGIN_S} s must be < risk.max_price_age_s"
            f" ({risk.max_price_age_s}), and stream_stale_after_s + {GUARDIAN_POLL_S} s (guardian"
            f" poll) + {STREAM_FALLBACK_MARGIN_S} s must be < risk.stop_attach_timeout_s"
            f" ({risk.stop_attach_timeout_s}); otherwise a silent stream blocks orders and the"
            " guardian before REST takes over. Lower stream_stale_after_s or poll_interval_s.",
        )
    ]


def _check_percentages(config: TaosConfig) -> list[ConfigIssue]:
    values = {f"risk.{name}": getattr(config.risk, name) for name in _RISK_PERCENT_FIELDS}
    values["llm.cost_ratio_monthly"] = config.llm.cost_ratio_monthly
    return [
        ConfigIssue(field, f"percentage must be > 0 and <= 100 (got {value})")
        for field, value in values.items()
        if not (0 < value <= _HUNDRED)
    ]


def _check_leverage(config: TaosConfig) -> list[ConfigIssue]:
    leverage = config.risk.max_leverage
    if leverage >= 1:
        return []
    return [ConfigIssue("risk.max_leverage", f"must be >= 1 (got {leverage})")]


def _check_daily_loss(config: TaosConfig) -> list[ConfigIssue]:
    risk = config.risk
    if risk.daily_loss_pct >= risk.max_risk_per_trade_pct:
        return []
    return [
        ConfigIssue(
            "risk.daily_loss_pct",
            f"must be >= risk.max_risk_per_trade_pct ({risk.daily_loss_pct} < "
            f"{risk.max_risk_per_trade_pct}); one losing trade would exceed the daily limit",
        )
    ]


def _check_exposure(config: TaosConfig) -> list[ConfigIssue]:
    risk = config.risk
    if risk.max_asset_exposure_pct <= risk.max_gross_exposure_pct:
        return []
    return [
        ConfigIssue(
            "risk.max_asset_exposure_pct",
            f"must be <= risk.max_gross_exposure_pct ({risk.max_asset_exposure_pct} > "
            f"{risk.max_gross_exposure_pct})",
        )
    ]


def _check_min_notional(config: TaosConfig) -> list[ConfigIssue]:
    # live_micro memakai lantai R8 (1.25 x min_notional), jadi aturan ini tidak berlaku.
    if config.mode == "live_micro":
        return []
    order_pct = config.risk.max_order_pct
    if order_pct <= 0:
        return []  # sudah dilaporkan oleh pemeriksaan persentase
    max_order = config.equity_allocation * order_pct / _HUNDRED
    issues: list[ConfigIssue] = []
    for name, venue in config.venues.items():
        if venue.min_notional is None or max_order >= venue.min_notional:
            continue
        needed = venue.min_notional * _HUNDRED / order_pct
        issues.append(
            ConfigIssue(
                f"venues.{name}.min_notional",
                f"largest order equity_allocation x max_order_pct = {_plain(max_order)} "
                f"{config.base_currency} is below min_notional {_plain(venue.min_notional)}; "
                f"minimum equity_allocation needed: {_plain(needed)} {config.base_currency}",
            )
        )
    return issues


def _check_base_currency_limits(config: TaosConfig) -> list[ConfigIssue]:
    """Batas USD tidak bisa dipakai pada mata uang dasar non-USD tanpa kurs (B50, review B15)."""
    usd = config.base_currency in USD_BASES
    issues: list[ConfigIssue] = []
    if config.mode == "live" and not usd and config.llm.live_budget_usd is None:
        issues.append(ConfigIssue("llm.live_budget_usd",
                                  f"required for mode live on base currency {config.base_currency}"
                                  " (the equity ratio cannot be converted to USD)"))  # fmt: skip
    if config.mode != "live_micro":
        return issues
    cap = config.risk.max_micro_order_quote or (config.risk.max_micro_order_usd if usd else None)
    if cap is None:
        base = config.base_currency
        reason = f"required for live_micro on base currency {base}: set a cap in {base}"
        return [*issues, ConfigIssue("risk.max_micro_order_quote", reason)]
    for name, venue in config.venues.items():
        floor = venue.min_notional * MICRO_NOTIONAL_FLOOR if venue.min_notional else None
        if floor is not None and cap < floor:
            field = ("risk.max_micro_order_quote" if config.risk.max_micro_order_quote
                     else "risk.max_micro_order_usd")  # fmt: skip
            issues.append(ConfigIssue(field, f"live_micro cap {_plain(cap)} is below 1.25 x "
                                      f"venues.{name}.min_notional ({_plain(floor)}): orders "
                                      "would be rejected by the venue"))  # fmt: skip
    return issues


def _check_mode_venues(config: TaosConfig) -> list[ConfigIssue]:
    if config.mode == "paper":
        return []
    if any(venue.type != "paper" for venue in config.venues.values()):
        return []
    return [
        ConfigIssue(
            "mode",
            f"mode '{config.mode}' requires at least one non-paper venue in 'venues'",
        )
    ]


def _check_hyperliquid(config: TaosConfig) -> list[ConfigIssue]:
    """F6L (B37): Hyperliquid hanya perps, hanya testnet, dan profilnya berhitung dalam USDC."""
    venues = {
        name: venue
        for name, venue in config.venues.items()
        if venue.type == "ccxt" and venue.exchange == HYPERLIQUID
    }
    issues: list[ConfigIssue] = []
    for name, venue in venues.items():
        if venue.market != "perp":
            issues.append(ConfigIssue(
                f"venues.{name}.market",
                f"Hyperliquid venues trade perps only; set market: perp (got {venue.market})",
            ))  # fmt: skip
        if not venue.testnet:
            issues.append(ConfigIssue(
                f"venues.{name}.testnet",
                "Hyperliquid mainnet belum didukung (F6L, B37); set testnet: true",
            ))  # fmt: skip
        if venue.market_slippage_pct > config.risk.emergency_slippage_pct:
            issues.append(ConfigIssue(
                f"venues.{name}.market_slippage_pct",
                f"must be <= risk.emergency_slippage_pct ({_plain(venue.market_slippage_pct)} >"
                f" {_plain(config.risk.emergency_slippage_pct)})",
            ))  # fmt: skip
    if venues and config.base_currency != "USDC":
        issues.append(ConfigIssue(
            "base_currency",
            f"a Hyperliquid profile is collateralised in USDC; set base_currency: USDC"
            f" (got {config.base_currency})",
        ))  # fmt: skip
    return issues


_plain = plain
