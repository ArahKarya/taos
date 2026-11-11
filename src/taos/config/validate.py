"""Validasi kombinasi config (FR-CFG-05). Semua pelanggaran dikumpulkan sekaligus."""

from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit

from taos.config.schema import TaosConfig, VenueConfig
from taos.domain.onchain import NATIVE_SOL_MINT
from taos.marketdata.jupiter_budget import (
    FEED_LANE_CALLS,
    FRESHNESS_MARGIN_S,
    GUARDIAN_POLL_S,
    ORDER_LANE_CALLS,
    RATE_WINDOW_S,
    feed_calls_per_window,
    order_calls_per_trade,
)

_HUNDRED = Decimal(100)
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


@dataclass(frozen=True)
class ConfigIssue:
    field: str
    reason: str

    def __str__(self) -> str:
        return f"{self.field}: {self.reason}"


def validate_combinations(config: TaosConfig) -> list[ConfigIssue]:
    return [
        *_check_percentages(config),
        *_check_leverage(config),
        *_check_daily_loss(config),
        *_check_exposure(config),
        *_check_min_notional(config),
        *_check_mode_venues(config),
        *_check_hyperliquid(config),
        *_check_dex(config),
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


def _check_dex(config: TaosConfig) -> list[ConfigIssue]:
    """F7-1 (B41-B44): venue DEX = spot bagi Risk Engine, paper saja sampai F7-3."""
    issues: list[ConfigIssue] = []
    for name, venue in config.venues.items():
        issues.extend(_solana_live(config, name, venue))
        if venue.chain is None:
            if venue.tokens:
                issues.append(
                    ConfigIssue(
                        f"venues.{name}.chain",
                        "tokens are only used by DEX venues; set chain: solana",
                    )
                )
            continue
        issues.extend(_dex_shape(name, venue))
        issues.extend(_dex_registry(name, venue))
        issues.extend(_dex_allowlist(config, name, venue))
        issues.extend(_dex_limits(config, name, venue))
    return issues


def _solana_live(config: TaosConfig, name: str, venue: VenueConfig) -> list[ConfigIssue]:
    """F7-3: venue Solana live hanya di live_micro dan hanya dengan registry DEX (chain)."""
    issues: list[ConfigIssue] = []
    if venue.type != "solana":
        if venue.live_swaps_acknowledged:
            field = f"venues.{name}.live_swaps_acknowledged"
            issues.append(ConfigIssue(field, "only for the live Solana venue (type: solana)"))
        return issues
    if config.mode != "live_micro":
        issues.append(ConfigIssue(f"venues.{name}.type", "the live Solana venue runs only in"
                                  f" mode live_micro (got {config.mode})"))  # fmt: skip
    if venue.chain != "solana":
        issues.append(ConfigIssue(f"venues.{name}.chain", "type: solana needs chain: solana"
                                  " and a token registry"))  # fmt: skip
    if venue.live_swaps_acknowledged and venue.cluster != "mainnet":
        # Jupiter hanya membangun transaksi mainnet; di devnet swap pasti gagal (review LOW 11).
        issues.append(ConfigIssue(f"venues.{name}.live_swaps_acknowledged",
                                  "Jupiter swaps exist on mainnet only; devnet tests the"
                                  " signer with `taos signer-selftest`"))  # fmt: skip
    if venue.rpc_url is not None and _has_credentials(venue.rpc_url):
        issues.append(ConfigIssue(
            f"venues.{name}.rpc_url",
            "looks like it carries a provider key (user info or query); put it in .env as"
            " SOLANA_RPC_URL and set rpc_url_env",
        ))  # fmt: skip
    return issues


def _has_credentials(url: str) -> bool:
    parts = urlsplit(url)
    return bool(parts.username or parts.password or parts.query)


def _dex_shape(name: str, venue: VenueConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    if venue.type not in {"paper", "solana"}:
        issues.append(
            ConfigIssue(
                f"venues.{name}.type",
                "a DEX venue is either paper or the Solana live venue (type: solana)",
            )
        )
    if venue.market != "spot":
        issues.append(
            ConfigIssue(
                f"venues.{name}.market", f"DEX venues are spot, long only (B44); got {venue.market}"
            )
        )
    return issues


def _dex_registry(name: str, venue: VenueConfig) -> list[ConfigIssue]:
    field = f"venues.{name}.tokens"
    if not venue.tokens:
        return [ConfigIssue(field, "a DEX venue needs a token registry")]
    issues: list[ConfigIssue] = []
    mints = [token.mint for token in venue.tokens.values()]
    if len(set(mints)) != len(mints):
        issues.append(ConfigIssue(field, "each mint may be registered only once"))
    if NATIVE_SOL_MINT not in mints:
        issues.append(
            ConfigIssue(
                field, f"register native SOL ({NATIVE_SOL_MINT}): network fees are paid in SOL"
            )
        )
    return issues


def _dex_allowlist(config: TaosConfig, name: str, venue: VenueConfig) -> list[ConfigIssue]:
    field = f"risk.allowlist.{name}"
    symbols = config.risk.allowlist.get(name, ())
    issues: list[ConfigIssue] = []
    if len(symbols) > 1:
        # Budget laju Jupiter gratis (review #132 H1): jalur feed hanya muat satu simbol.
        issues.append(ConfigIssue(field, "a Jupiter venue fits one symbol in the free"
                                         f" rate budget; got {len(symbols)}"))  # fmt: skip
    for symbol in symbols:
        issues.extend(_dex_symbol(config, name, venue, symbol))
    return issues


def _dex_symbol(
    config: TaosConfig, name: str, venue: VenueConfig, symbol: str
) -> list[ConfigIssue]:
    field = f"risk.allowlist.{name}"
    base, _sep, quote = symbol.partition("/")
    missing = [t for t in (base, quote) if t not in venue.tokens]
    if missing:
        return [ConfigIssue(field, f"{symbol}: token {', '.join(missing)} is not registered"
                                   f" in venues.{name}.tokens")]  # fmt: skip
    if venue.tokens[quote].mint == NATIVE_SOL_MINT:
        # Ekuitas, fee jaringan, dan PnL dihitung dalam token quote; pasangan X/SOL belum didukung.
        return [ConfigIssue(field, f"{symbol}: SOL as the quote token is not supported")]
    issues: list[ConfigIssue] = []
    if quote != config.base_currency:
        issues.append(ConfigIssue(field, f"{symbol}: quote token must be base_currency"
                                         f" {config.base_currency}"))  # fmt: skip
    if venue.tokens[base].reference is None:
        issues.append(ConfigIssue(f"venues.{name}.tokens.{base}",
                                  "a base token needs a reference symbol for candles"))  # fmt: skip
    if venue.tokens[base].mint != NATIVE_SOL_MINT:
        issues.extend(_sol_reference(name, venue))
    return issues


def _sol_reference(name: str, venue: VenueConfig) -> list[ConfigIssue]:
    """Base bukan SOL: fee jaringan dinilai dengan harga SOL dari pasar acuan."""
    for symbol, token in venue.tokens.items():
        if token.mint == NATIVE_SOL_MINT and token.reference is None:
            return [ConfigIssue(f"venues.{name}.tokens.{symbol}", "SOL needs a reference symbol"
                                " to value network fees for non-SOL pairs")]  # fmt: skip
    return []


def _dex_limits(config: TaosConfig, name: str, venue: VenueConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    slippage_pct = Decimal(venue.slippage_bps) / _HUNDRED
    if slippage_pct > config.risk.emergency_slippage_pct:
        issues.append(ConfigIssue(
            f"venues.{name}.slippage_bps",
            f"must be <= risk.emergency_slippage_pct ({_plain(slippage_pct)}% >"
            f" {_plain(config.risk.emergency_slippage_pct)}%)",
        ))  # fmt: skip
    issues.extend(_dex_budget(config, name, venue))
    issues.extend(_dex_freshness(config, venue))
    return issues


def _dex_budget(config: TaosConfig, name: str, venue: VenueConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    symbols = max(len(config.risk.allowlist.get(name, ())), 1)
    feed = feed_calls_per_window(venue.quote_ttl_s, symbols)
    if feed > FEED_LANE_CALLS:
        issues.append(ConfigIssue(
            f"venues.{name}.quote_ttl_s",
            f"price feed needs {feed} Jupiter requests per {RATE_WINDOW_S:g} s; the free rate"
            f" budget reserves {FEED_LANE_CALLS} (raise quote_ttl_s to >= 10)",
        ))  # fmt: skip
    order = order_calls_per_trade(len(venue.book_multiples))
    if order > ORDER_LANE_CALLS:
        issues.append(ConfigIssue(
            f"venues.{name}.book_multiples",
            f"an order needs {order} Jupiter requests; the free rate budget leaves"
            f" {ORDER_LANE_CALLS} per {RATE_WINDOW_S:g} s (use one level; raise quote_notional"
            " for more R13 depth)",
        ))  # fmt: skip
    return issues


def _dex_freshness(config: TaosConfig, venue: VenueConfig) -> list[ConfigIssue]:
    """Quote ter-cache tidak boleh basi bagi R4 (feed harga) maupun guardian (review H1)."""
    risk, ttl = config.risk, venue.quote_ttl_s
    issues: list[ConfigIssue] = []
    need_age = ttl + config.marketdata.poll_interval_s + FRESHNESS_MARGIN_S
    if risk.max_price_age_s < need_age:
        issues.append(ConfigIssue(
            "risk.max_price_age_s",
            f"a DEX quote can be quote_ttl_s + marketdata.poll_interval_s old; set"
            f" max_price_age_s >= {need_age} (got {risk.max_price_age_s})",
        ))  # fmt: skip
    need_guard = ttl + GUARDIAN_POLL_S + FRESHNESS_MARGIN_S
    if risk.stop_attach_timeout_s < need_guard:
        issues.append(ConfigIssue(
            "risk.stop_attach_timeout_s",
            "the stop guardian treats a quote older than stop_attach_timeout_s as stale and"
            f" closes; set stop_attach_timeout_s >= {need_guard}"
            f" (got {risk.stop_attach_timeout_s})",
        ))  # fmt: skip
    return issues


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")
