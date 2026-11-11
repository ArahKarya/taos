"""Validasi venue DEX (F7, B41-B44, B47): spot bagi Risk Engine, paper saja, budget laju gratis.

Satu set aturan untuk semua chain; yang berbeda per chain hanya penyedia quote (budget lajunya),
token native pembayar fee, dan field khusus chain:
- `solana`: Jupiter lite-api, satuan = permintaan HTTP (feed 3 + order 2 / 10 s), token native
  SOL;
- `base`: RPC publik Base untuk Uniswap v3 QuoterV2, satuan = ITEM JSON-RPC (penyedia membatasi
  ~25 item/s, tiap item batch dihitung; budget 20 item/s = feed 10 + order 10). Bobot satu quote =
  1 (`eth_gasPrice`) + 2 x jumlah `fee_tiers` (default 5). Token native = WETH (gas dibayar ETH).
"""

import math
from decimal import Decimal

from taos.config.issues import ConfigIssue, plain
from taos.config.schema import TaosConfig, VenueConfig
from taos.domain.onchain import SOLANA, native_token_id
from taos.marketdata.dex_budget import FRESHNESS_MARGIN_S, GUARDIAN_POLL_S, DexBudget
from taos.marketdata.evm_rpc import BASE_RPC_BUDGET
from taos.marketdata.jupiter_budget import JUPITER_BUDGET

_HUNDRED = Decimal(100)
BUDGETS: dict[str, DexBudget] = {SOLANA: JUPITER_BUDGET, "base": BASE_RPC_BUDGET}
_NATIVE_NAMES = {SOLANA: "SOL", "base": "WETH"}
_EVM_ONLY_FIELDS = ("rpc_url", "quoter_address", "fee_tiers")
_SOLANA_ONLY_FIELDS = ("priority_fee_lamports",)
_NON_EVM_DEX_FIELDS = ("base_url", *_SOLANA_ONLY_FIELDS)  # base_url = REST Jupiter/CEX
_NUMBER_WORDS = {1: "one symbol", 2: "two symbols", 3: "three symbols"}


def check_dex(config: TaosConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    for name, venue in config.venues.items():
        if venue.chain is None:
            if venue.tokens:
                issues.append(ConfigIssue(f"venues.{name}.chain", "tokens are only used by DEX"
                                          " venues; set chain: solana or base"))  # fmt: skip
            issues.extend(_foreign_fields(name, venue, _EVM_ONLY_FIELDS, "EVM DEX venues"))
            continue
        issues.extend(_dex_shape(name, venue))
        issues.extend(_dex_chain_fields(name, venue))
        issues.extend(_dex_registry(name, venue))
        issues.extend(_dex_allowlist(config, name, venue))
        issues.extend(_dex_limits(config, name, venue))
    return issues


def _chain(venue: VenueConfig) -> str:
    assert venue.chain is not None  # noqa: S101 - dipanggil hanya untuk venue DEX
    return venue.chain


def _dex_shape(name: str, venue: VenueConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    if venue.type != "paper":
        until = ("the Solana live venue (F7-3)" if venue.chain == SOLANA
                 else "an EVM signer and live venue exist (B47)")  # fmt: skip
        reason = f"DEX venues are paper-only until {until}"
        issues.append(ConfigIssue(f"venues.{name}.type", reason))
    if venue.market != "spot":
        reason = f"DEX venues are spot, long only (B44); got {venue.market}"
        issues.append(ConfigIssue(f"venues.{name}.market", reason))
    return issues


def _dex_chain_fields(name: str, venue: VenueConfig) -> list[ConfigIssue]:
    """Field khusus chain lain kemungkinan besar salah salin profil: tolak, jangan diabaikan."""
    foreign = _EVM_ONLY_FIELDS if venue.chain == SOLANA else _NON_EVM_DEX_FIELDS
    return _foreign_fields(name, venue, foreign, f"chain {venue.chain}")


def _foreign_fields(
    name: str, venue: VenueConfig, fields: tuple[str, ...], owner: str
) -> list[ConfigIssue]:
    # Dibanding default (bukan `model_fields_set`): `config dump` menulis semua field, termasuk
    # default, jadi hanya nilai yang benar-benar diubah yang salah tempat.
    label = owner if owner.startswith("chain") else f"venues other than {owner}"
    defaults = type(venue).model_fields
    return [
        ConfigIssue(f"venues.{name}.{field}", f"not used by {label}")
        for field in fields
        if getattr(venue, field) != defaults[field].get_default(call_default_factory=True)
    ]


def quote_weight(venue: VenueConfig) -> int:
    """Unit budget satu quote: 1 permintaan Jupiter, atau item batch QuoterV2 (gas + 2/tier)."""
    return 1 if venue.chain == SOLANA else 1 + 2 * len(venue.fee_tiers)


def _dex_registry(name: str, venue: VenueConfig) -> list[ConfigIssue]:
    field = f"venues.{name}.tokens"
    if not venue.tokens:
        return [ConfigIssue(field, "a DEX venue needs a token registry")]
    solana = venue.chain == SOLANA
    wanted, other = ("mint", "address") if solana else ("address", "mint")
    issues = [
        ConfigIssue(
            f"{field}.{symbol}", f"chain {venue.chain} tokens need `{wanted}`, not `{other}`"
        )
        for symbol, token in venue.tokens.items()
        if (token.mint is None) == solana
    ]
    ids = [token.token_id for token in venue.tokens.values()]
    if len(set(ids)) != len(ids):
        issues.append(ConfigIssue(field, f"each {wanted} may be registered only once"))
    native = native_token_id(_chain(venue))
    if native not in ids:
        reason = (
            f"register native SOL ({native}): network fees are paid in SOL"
            if solana
            else f"register WETH ({native}): gas is paid in ETH and valued as WETH"
        )
        issues.append(ConfigIssue(field, reason))
    return issues


def _dex_allowlist(config: TaosConfig, name: str, venue: VenueConfig) -> list[ConfigIssue]:
    field = f"risk.allowlist.{name}"
    symbols = config.risk.allowlist.get(name, ())
    budget = BUDGETS[_chain(venue)]
    fits = budget.max_symbols(venue.quote_ttl_s, quote_weight(venue))
    issues: list[ConfigIssue] = []
    if len(symbols) > fits:
        # Budget laju gratis (review #132 H1): jalur feed hanya muat sekian simbol.
        issues.append(ConfigIssue(field, f"a {budget.provider} venue fits"
                                  f" {_NUMBER_WORDS.get(fits, f'{fits} symbols')} in the free"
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
    native, native_name = native_token_id(_chain(venue)), _NATIVE_NAMES[_chain(venue)]
    if venue.tokens[quote].token_id == native:
        # Ekuitas, fee jaringan, dan PnL dihitung dalam token quote; pasangan X/native belum ada.
        return [ConfigIssue(field, f"{symbol}: {native_name} as the quote token is not supported")]
    issues: list[ConfigIssue] = []
    if quote != config.base_currency:
        issues.append(ConfigIssue(field, f"{symbol}: quote token must be base_currency"
                                         f" {config.base_currency}"))  # fmt: skip
    if venue.tokens[base].reference is None:
        issues.append(ConfigIssue(f"venues.{name}.tokens.{base}",
                                  "a base token needs a reference symbol for candles"))  # fmt: skip
    if venue.tokens[base].token_id != native:
        issues.extend(_native_reference(name, venue, native, native_name))
    return issues


def _native_reference(
    name: str, venue: VenueConfig, native: str, native_name: str
) -> list[ConfigIssue]:
    """Base bukan token native: fee jaringan dinilai dengan harga native dari pasar acuan."""
    for symbol, token in venue.tokens.items():
        if token.token_id == native and token.reference is None:
            return [ConfigIssue(f"venues.{name}.tokens.{symbol}", f"{native_name} needs a"
                                " reference symbol to value network fees for non-"
                                f"{native_name} pairs")]  # fmt: skip
    return []


def _dex_limits(config: TaosConfig, name: str, venue: VenueConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    slippage_pct = Decimal(venue.slippage_bps) / _HUNDRED
    if slippage_pct > config.risk.emergency_slippage_pct:
        issues.append(ConfigIssue(
            f"venues.{name}.slippage_bps",
            f"must be <= risk.emergency_slippage_pct ({plain(slippage_pct)}% >"
            f" {plain(config.risk.emergency_slippage_pct)}%)",
        ))  # fmt: skip
    issues.extend(_dex_budget(config, name, venue))
    issues.extend(_dex_freshness(config, venue))
    return issues


def _min_ttl(budget: DexBudget, symbols: int, weight: int) -> int | None:
    """TTL terkecil (s) yang membuat feed `symbols` simbol muat di jalur feed."""
    for ttl in range(1, 601):
        if budget.feed_calls_per_window(ttl, symbols, weight) <= budget.feed_capacity(ttl):
            return ttl
    return None


def _dex_budget(config: TaosConfig, name: str, venue: VenueConfig) -> list[ConfigIssue]:
    budget, weight = BUDGETS[_chain(venue)], quote_weight(venue)
    window, provider, unit = f"{budget.window_s:g} s", budget.provider, budget.unit
    if weight > min(budget.feed_calls, budget.order_calls):
        reason = (f"one quote is {weight} {unit}; the free rate budget allows"
                  f" {budget.order_calls} per {window}")  # fmt: skip
        return [ConfigIssue(f"venues.{name}.fee_tiers", reason)]
    issues: list[ConfigIssue] = []
    symbols = max(len(config.risk.allowlist.get(name, ())), 1)
    ttl = venue.quote_ttl_s
    feed = budget.feed_calls_per_window(ttl, symbols, weight)
    if feed > budget.feed_capacity(ttl):
        issues.append(ConfigIssue(
            f"venues.{name}.quote_ttl_s",
            f"price feed needs {feed} {provider} {unit} per {max(ttl, budget.window_s):g} s; the"
            f" free rate budget reserves {budget.feed_capacity(ttl)} (raise quote_ttl_s to >="
            f" {_min_ttl(budget, symbols, weight)})",
        ))  # fmt: skip
    order = budget.order_calls_per_trade(len(venue.book_multiples), weight)
    if order > budget.order_calls:
        levels = (budget.order_calls // weight - 1) // budget.calls_per_level + 1
        issues.append(ConfigIssue(
            f"venues.{name}.book_multiples",
            f"an order needs {order} {provider} {unit}; the free rate budget leaves"
            f" {budget.order_calls} per {window} (use at most {levels} level(s); raise"
            " quote_notional for more R13 depth)",
        ))  # fmt: skip
    return issues


def _dex_freshness(config: TaosConfig, venue: VenueConfig) -> list[ConfigIssue]:
    """Quote ter-cache tidak boleh basi bagi R4 (feed harga) maupun guardian (review H1)."""
    risk = config.risk
    # Bila beli + jual satu pembaruan tidak muat sekaligus di jalur feed, leg kedua menunggu satu
    # jendela; stempel quote = leg tertua, jadi tunggu itu menambah umur quote (review #136 M1e).
    wait = math.ceil(BUDGETS[_chain(venue)].leg_wait_s(quote_weight(venue)))
    ttl = venue.quote_ttl_s + wait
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
