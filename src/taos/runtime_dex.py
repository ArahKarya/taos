"""Perakitan runtime/backtest untuk venue DEX paper (F7): sumber quote + venue per chain.

- `chain: solana` -> `JupiterQuoteSource` + `PaperDexVenue` (fee lamport tetap, F7-1).
- `chain: base`   -> `UniswapV3QuoteSource` (QuoterV2 via `eth_call` RPC publik) +
  `QuoteDexVenue` (fee gas dari quote, F7-4/B47).
Candle selalu dari pasar acuan Binance publik. Keduanya tanpa stop native (stop guardian).
"""

import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

from taos.config.schema import TaosConfig, VenueConfig
from taos.domain.evm import DEPLOYMENTS
from taos.domain.onchain import Token
from taos.marketdata.dex_quotes import LadderSettings, ReferenceSource
from taos.marketdata.jupiter import DEFAULT_BASE_URL as JUPITER_BASE_URL
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings
from taos.marketdata.uniswap_v3 import UniswapV3QuoteSource, UniswapV3Settings
from taos.venues.paper_dex import PaperDexVenue, QuoteDexVenue


def dex_tokens(venue: VenueConfig) -> dict[str, Token]:
    chain = venue.chain or "solana"
    return {
        symbol: Token(symbol, token.token_id, token.decimals, token.reference, chain=chain)
        for symbol, token in venue.tokens.items()
    }


def _ladder(venue: VenueConfig, max_quote_age_s: int) -> LadderSettings:
    return LadderSettings(
        max_quote_age=timedelta(seconds=max_quote_age_s),
        quote_notional=venue.quote_notional,
        book_multiples=venue.book_multiples,
        quote_ttl=timedelta(seconds=venue.quote_ttl_s),
        min_notional=venue.min_notional or Decimal(1),
    )


def jupiter_settings(venue: VenueConfig, *, max_quote_age_s: int) -> JupiterSettings:
    ladder = _ladder(venue, max_quote_age_s)
    return JupiterSettings(**vars(ladder), slippage_bps=venue.slippage_bps)


def uniswap_settings(venue: VenueConfig, *, max_quote_age_s: int) -> UniswapV3Settings:
    deployment = DEPLOYMENTS[venue.chain or "base"]
    ladder = _ladder(venue, max_quote_age_s)
    settings = UniswapV3Settings(**vars(ladder), fee_tiers=venue.fee_tiers)
    return replace(settings, chain_id=deployment.chain_id, weth=deployment.weth,
                   quoter=venue.quoter_address or deployment.quoter_v2)  # fmt: skip


def dex_source(
    venue: VenueConfig,
    reference: ReferenceSource,
    clock: Callable[[], datetime],
    *,
    max_quote_age_s: int,
) -> JupiterQuoteSource | UniswapV3QuoteSource:
    age = max_quote_age_s
    if venue.chain == "solana":
        # F7-1 (B42): harga dari quote Jupiter nyata.
        settings = jupiter_settings(venue, max_quote_age_s=age)
        return JupiterQuoteSource(dex_tokens(venue), reference, settings=settings,
                                  base_url=venue.base_url or JUPITER_BASE_URL,
                                  clock=clock)  # fmt: skip
    # F7-4 (B47): harga dari Uniswap v3 QuoterV2 lewat eth_call RPC publik (read-only).
    deployment = DEPLOYMENTS[venue.chain or "base"]
    settings_v3 = uniswap_settings(venue, max_quote_age_s=age)
    return UniswapV3QuoteSource(dex_tokens(venue), reference, settings=settings_v3,
                                rpc_url=venue.rpc_url or deployment.rpc_url,
                                clock=clock)  # fmt: skip


def paper_dex_venue(
    config: TaosConfig,
    name: str,
    source: object,
    connection: sqlite3.Connection,
    clock: Callable[[], datetime],
) -> QuoteDexVenue | None:
    """Venue paper DEX untuk chain venue; None bila `source` bukan sumber quote chain itu."""
    venue = config.venues[name]
    slippage, emergency = venue.slippage_bps, config.risk.emergency_slippage_pct
    if venue.chain == "solana" and isinstance(source, JupiterQuoteSource):
        return PaperDexVenue(name, source, connection, slippage_bps=slippage,
                             emergency_slippage_pct=emergency,
                             priority_fee_lamports=venue.priority_fee_lamports,
                             clock=clock)  # fmt: skip
    if venue.chain == "base" and isinstance(source, UniswapV3QuoteSource):
        # Review #136 L1: alamat tanpa kontrak atau `decimals()` beda dari config = salah salin
        # alamat/desimal; harga dan qty akan salah skala. Dicek sekali, fail-closed.
        source.verify_tokens()
        return QuoteDexVenue(name, source, connection, slippage_bps=slippage,
                             emergency_slippage_pct=emergency, clock=clock)  # fmt: skip
    return None
