"""F7-4: paper DEX EVM (Base, Uniswap v3) — logika paper DEX bersama, fee gas dalam USDC."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

import pytest

from taos.domain.onchain import Token
from taos.journal import db
from taos.marketdata.dex_quotes import SwapQuote
from taos.marketdata.uniswap_v3 import UniswapV3QuoteSource, UniswapV3Settings
from taos.venues.base import OrderRequest, VenueError
from taos.venues.paper_dex import QuoteDexVenue
from tests.unit.marketdata.uniswap_fake import CBBTC, USDC, WETH, FakeBaseRpc

D = Decimal
T0 = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
SINCE = datetime(2026, 1, 1, tzinfo=UTC)
# (81_619 + 21_000) gas x 6_000_000 wei
GAS_ETH = D("0.000000615714")
TOKENS = {
    "WETH": Token("WETH", WETH, 18, "ETH/USDT", chain="base"),
    "USDC": Token("USDC", USDC, 6, chain="base"),
    "CBBTC": Token("CBBTC", CBBTC, 8, "BTC/USDT", chain="base"),
}


class _NoCandles:
    def candles(self, *args: object, **kwargs: object) -> list[object]:
        raise AssertionError("not used")


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[object]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield connection
    connection.close()


def _source(fake: FakeBaseRpc, tokens: dict[str, Token] | None = None) -> UniswapV3QuoteSource:
    return UniswapV3QuoteSource(tokens or TOKENS, _NoCandles(), client=fake.client(),  # type: ignore[arg-type]
                                clock=lambda: T0, sleep=lambda _s: None,
                                settings=UniswapV3Settings(quote_notional=D(10)))  # fmt: skip


def _venue(conn: object, fake: FakeBaseRpc, *, slippage_bps: int = 50,
           emergency: str = "3", source: object = None) -> QuoteDexVenue:  # fmt: skip
    venue = QuoteDexVenue("uni", source or _source(fake), conn,  # type: ignore[arg-type]
                          slippage_bps=slippage_bps, emergency_slippage_pct=D(emergency),
                          clock=lambda: T0)  # fmt: skip
    venue.seed_balance("USDC", D(10_000))
    return venue


def _order(cid: str = "c1", **overrides: object) -> OrderRequest:
    values: dict[str, object] = {"client_order_id": cid, "symbol": "WETH/USDC", "side": "buy",
                                 "type": "market", "qty": D("0.5")}  # fmt: skip
    values.update(overrides)
    return OrderRequest(**values)  # type: ignore[arg-type]


def _bal(venue: QuoteDexVenue, asset: str) -> Decimal:
    balance = venue.balances().get(asset)
    return balance.free if balance else D(0)


def _gas_usdc(eth_price: Decimal) -> Decimal:
    return (GAS_ETH * eth_price).quantize(D("0.000001"), rounding=ROUND_CEILING)


def _last_main_call(fake: FakeBaseRpc) -> str:
    calls = [c for c in fake.requests[-1] if c["method"] == "eth_call"]
    return str(calls[0]["params"][0]["data"])  # type: ignore[index]


def test_capabilities_have_no_native_stop(conn: object) -> None:
    caps = _venue(conn, FakeBaseRpc()).capabilities()

    assert not caps.native_stop
    assert not caps.perp


def test_buy_fills_from_exact_out_quote_with_gas_fee_in_usdc(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D(0), charge_fee=False)
    venue = _venue(conn, fake)

    ack = venue.place(_order(qty=D("0.5")))

    assert ack.accepted, ack.reason
    assert _last_main_call(fake).startswith("0xbd21704a")  # quoteExactOutputSingle
    assert WETH[2:].lower() in _last_main_call(fake)[74:138]  # tokenOut = WETH
    (fill,) = venue.fetch_fills(SINCE)
    assert (fill.qty, fill.price) == (D("0.5"), D(2000))
    assert (fill.fee, fill.fee_asset) == (_gas_usdc(D(2000)), "USDC")
    assert fill.fee == D("0.001232")  # 0.000000615714 ETH x 2000 USDC, dibulatkan ke atas
    assert _bal(venue, "WETH") == D("0.5")
    assert _bal(venue, "USDC") == D(10_000) - D(1000) - fill.fee


def test_sell_fills_from_exact_in_quote(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D(0), charge_fee=False)
    venue = _venue(conn, fake)
    venue.place(_order("b1", qty=D(1)))
    usdc = _bal(venue, "USDC")

    ack = venue.place(_order("s1", side="sell", qty=D(1), reduce_only=True))

    assert ack.status == "FILLED"
    assert _last_main_call(fake).startswith("0xc6a5026a")  # quoteExactInputSingle
    fill = venue.fetch_fills(SINCE)[-1]
    assert fill.price == D(2000)
    assert _bal(venue, "WETH") == 0
    assert _bal(venue, "USDC") == usdc + D(2000) - _gas_usdc(D(2000))


def test_fill_uses_best_fee_tier(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D(2000), 3000: D(1994)}, impact_per_quote=D(0))
    venue = _venue(conn, fake, slippage_bps=100)

    venue.place(_order(qty=D(1)))

    (fill,) = venue.fetch_fills(SINCE)
    assert fill.price == D("1999.982")  # 1994 x 1.003 < 2000 x 1.0005 = 2001


def test_gas_for_non_weth_base_is_valued_with_weth_quote(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D(0), charge_fee=False)
    venue = _venue(conn, fake)

    ack = venue.place(_order(symbol="CBBTC/USDC", qty=D("0.01")))

    assert ack.accepted, ack.reason
    (fill,) = venue.fetch_fills(SINCE)
    assert fill.fee == _gas_usdc(D(2000))  # harga WETH dari quote WETH/USDC (bid)


def test_opening_swap_refused_when_impact_exceeds_slippage_bps(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D("0.00001"), charge_fee=False)
    venue = _venue(conn, fake, slippage_bps=50)

    ack = venue.place(_order(qty=D("0.5")))  # 1000 USDC -> impact ~1%

    assert not ack.accepted
    assert "price impact" in ack.reason
    assert "slippage_bps" in ack.reason
    assert _bal(venue, "USDC") == D(10_000)


def test_reducing_swap_uses_emergency_bound(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D(0), charge_fee=False)
    venue = _venue(conn, fake, slippage_bps=50, emergency="3")
    venue.place(_order("b1", qty=D("0.5")))
    fake.impact_per_quote = D("0.00001")  # jual 1000 USDC -> ~1%: > 0.5% tetapi < 3%

    assert venue.place(_order("s1", side="sell", qty=D("0.5"), reduce_only=True)).accepted


def test_no_shorts(conn: object) -> None:
    fake = FakeBaseRpc()
    venue = _venue(conn, fake)
    calls = fake.calls()

    ack = venue.place(_order(side="sell", qty=D("0.1")))

    assert not ack.accepted
    assert "no shorts" in ack.reason
    assert fake.calls() == calls  # tidak ada quote untuk order yang pasti ditolak


def test_only_market_swaps(conn: object) -> None:
    ack = _venue(conn, FakeBaseRpc()).place(_order(type="limit", limit_price=D(1900)))

    assert not ack.accepted
    assert "market" in ack.reason


def test_missing_gas_figure_fails_closed(conn: object) -> None:
    class NoGas(UniswapV3QuoteSource):
        def swap_quote(self, input_symbol: str, output_symbol: str, amount: Decimal, *,
                       exact_out: bool = False) -> SwapQuote:  # fmt: skip
            quote = super().swap_quote(input_symbol, output_symbol, amount, exact_out=exact_out)
            return SwapQuote(quote.input, quote.output, quote.in_amount, quote.out_amount,
                             quote.price_impact_pct, quote.received_ts)  # fmt: skip

    fake = FakeBaseRpc(impact_per_quote=D(0))
    source = NoGas(TOKENS, _NoCandles(), client=fake.client(), clock=lambda: T0)  # type: ignore[arg-type]
    venue = _venue(conn, fake, source=source)

    with pytest.raises(VenueError, match="no network fee") as caught:
        venue.place(_order(qty=D("0.01")))
    assert not caught.value.transient


def test_missing_weth_in_registry_fails_closed(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D(0), charge_fee=False)
    tokens = {k: v for k, v in TOKENS.items() if k != "WETH"}
    venue = _venue(conn, fake, source=_source(fake, tokens))

    with pytest.raises(VenueError, match="native fee token"):
        venue.place(_order(symbol="CBBTC/USDC", qty=D("0.01")))


def test_rpc_failures_map_to_venue_errors(conn: object) -> None:
    fake = FakeBaseRpc(impact_per_quote=D(0))
    venue = _venue(conn, fake)
    venue.place(_order("warm", qty=D("0.01")))  # quote acuan masuk cache

    fake.statuses = [429, 429, 429]
    with pytest.raises(VenueError, match="Uniswap v3 quote failed") as transient:
        venue.place(_order("c2", qty=D("0.01")))
    assert transient.value.transient

    fake.tiers = {}
    with pytest.raises(VenueError) as permanent:
        venue.place(_order("c3", qty=D("0.01")))
    assert not permanent.value.transient
    assert venue.get_order("c3") is None  # tidak ada yang tersimpan: aman dikirim ulang
