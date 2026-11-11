"""F7-4: paper DEX EVM (Base, Uniswap v3) — logika paper DEX bersama (termasuk perbaikan review
#132: jalur budget, potongan exit, jeda exit), fee gas dalam USDC."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

import pytest

from taos.domain.onchain import Token
from taos.domain.types import Fill, PriceQuote
from taos.journal import db
from taos.marketdata.dex_quotes import SwapQuote
from taos.marketdata.uniswap_v3 import UniswapV3QuoteSource, UniswapV3Settings
from taos.venues.base import OrderRequest, VenueBackoffError, VenueError
from taos.venues.paper_dex import QuoteDexVenue
from tests.unit.marketdata.uniswap_fake import CBBTC, USDC, WETH, FakeBaseRpc

D = Decimal
T0 = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
SINCE = datetime(2026, 1, 1, tzinfo=UTC)
GAS_ETH = D("0.000000615714")  # (81_619 + 21_000) gas x 6_000_000 wei
TOKENS = {
    "WETH": Token("WETH", WETH, 18, "ETH/USDT", chain="base"),
    "USDC": Token("USDC", USDC, 6, chain="base"),
    "CBBTC": Token("CBBTC", CBBTC, 8, "BTC/USDT", chain="base"),
}


class _Reference:
    """Pasar acuan palsu: harga ETH (fee gas pasangan non-WETH)."""

    eth_bid = D(1800)

    def candles(self, *args: object, **kwargs: object) -> list[object]:
        raise AssertionError("not used")

    def quote(self, symbol: str) -> PriceQuote:
        assert symbol == "ETH/USDT"
        return PriceQuote("binance", symbol, self.eth_bid, self.eth_bid, self.eth_bid, T0, T0)


class Clock:
    """Jam dinding dan monotonic bersama: jendela laju bergerak bersama waktu test."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return (self.now - T0).total_seconds()

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[object]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield connection
    connection.close()


def _fake(impact: str = "0") -> FakeBaseRpc:
    return FakeBaseRpc(tiers={500: D(2000)}, impact_per_quote=D(impact), charge_fee=False)


def _source(
    fake: FakeBaseRpc,
    clock: Clock | None,
    tokens: dict[str, Token] | None = None,
    cls: type[UniswapV3QuoteSource] = UniswapV3QuoteSource,
) -> UniswapV3QuoteSource:
    ticks = iter(range(0, 10**9, 100))  # tanpa clock: jendela laju selalu kosong
    return cls(tokens or TOKENS, _Reference(), client=fake.client(),  # type: ignore[arg-type]
               clock=clock or (lambda: T0), sleep=lambda _s: None,
               monotonic=clock.monotonic if clock else lambda: float(next(ticks)),
               settings=UniswapV3Settings(quote_notional=D(10)))  # fmt: skip


def _venue(conn: object, fake: FakeBaseRpc, clock: Clock | None = None, *,  # noqa: PLR0913
           slippage_bps: int = 50, emergency: str = "3", source: UniswapV3QuoteSource | None = None,
           warm: bool = True) -> QuoteDexVenue:  # fmt: skip
    """Venue + sumber; quote WETH/USDC dan CBBTC/USDC di cache seperti saat feed berjalan."""
    source = source or _source(fake, clock)
    venue = QuoteDexVenue("uni", source, conn,  # type: ignore[arg-type]
                          slippage_bps=slippage_bps, emergency_slippage_pct=D(emergency),
                          clock=clock or (lambda: T0))  # fmt: skip
    venue.seed_balance("USDC", D(10_000))
    if warm:
        for symbol in ("WETH/USDC", "CBBTC/USDC"):
            if symbol.split("/")[0] in source.tokens:
                source.quote(symbol)
    return venue


def _later(venue: QuoteDexVenue, clock: Clock, seconds: float) -> None:
    """Waktu berjalan; feed harga memperbarui quote seperti di runtime."""
    clock.advance(seconds)
    venue._dex.quote("WETH/USDC")  # type: ignore[attr-defined]  # pyright: ignore[reportPrivateUsage]


def _order(cid: str = "c1", **overrides: object) -> OrderRequest:
    values: dict[str, object] = {"client_order_id": cid, "symbol": "WETH/USDC", "side": "buy",
                                 "type": "market", "qty": D("0.5")}  # fmt: skip
    values.update(overrides)
    return OrderRequest(**values)  # type: ignore[arg-type]


def _bal(venue: QuoteDexVenue, asset: str) -> Decimal:
    balance = venue.balances().get(asset)
    return balance.free if balance else D(0)


def _fills(venue: QuoteDexVenue) -> tuple[Fill, ...]:
    return venue.fetch_fills(SINCE)


def _gas_usdc(eth_price: Decimal) -> Decimal:
    return (GAS_ETH * eth_price).quantize(D("0.000001"), rounding=ROUND_CEILING)


def _last_main_call(fake: FakeBaseRpc) -> str:
    calls = [c for c in fake.requests[-1] if c["method"] == "eth_call"]
    return str(calls[0]["params"][0]["data"])  # type: ignore[index]


def _hold(venue: QuoteDexVenue, fake: FakeBaseRpc, qty: str) -> None:
    impact = fake.impact_per_quote
    fake.impact_per_quote = D(0)
    assert venue.place(_order(f"hold-{qty}", qty=D(qty))).accepted
    fake.impact_per_quote = impact


def test_capabilities_have_no_native_stop(conn: object) -> None:
    caps = _venue(conn, _fake()).capabilities()

    assert not caps.native_stop
    assert not caps.perp


def test_buy_fills_from_exact_out_quote_with_gas_fee_in_usdc(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake)

    ack = venue.place(_order(qty=D("0.5")))

    assert ack.accepted, ack.reason
    assert _last_main_call(fake).startswith("0xbd21704a")  # quoteExactOutputSingle
    assert WETH[2:].lower() in _last_main_call(fake)[74:138]  # tokenOut = WETH
    (fill,) = _fills(venue)
    assert (fill.qty, fill.price) == (D("0.5"), D(2000))
    assert (fill.fee, fill.fee_asset) == (_gas_usdc(D(2000)), "USDC")
    assert fill.fee == D("0.001232")  # 0.000000615714 ETH x 2000 USDC, dibulatkan ke atas
    assert _bal(venue, "WETH") == D("0.5")
    assert _bal(venue, "USDC") == D(10_000) - D(1000) - fill.fee


def test_sell_fills_from_exact_in_quote(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake)
    venue.place(_order("b1", qty=D(1)))
    usdc = _bal(venue, "USDC")

    ack = venue.place(_order("s1", side="sell", qty=D(1), reduce_only=True))

    assert ack.status == "FILLED"
    assert _last_main_call(fake).startswith("0xc6a5026a")  # quoteExactInputSingle
    assert _fills(venue)[-1].price == D(2000)
    assert _bal(venue, "WETH") == 0
    assert _bal(venue, "USDC") == usdc + D(2000) - _gas_usdc(D(2000))


def test_fill_uses_best_fee_tier(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D(2000), 3000: D(1994)}, impact_per_quote=D(0))
    venue = _venue(conn, fake, slippage_bps=100)

    venue.place(_order(qty=D(1)))

    assert _fills(venue)[0].price == D("1999.982")  # 1994 x 1.003 < 2000 x 1.0005 = 2001


def test_gas_for_non_weth_base_is_valued_with_the_reference_eth_price(conn: object) -> None:
    venue = _venue(conn, _fake())

    ack = venue.place(_order(symbol="CBBTC/USDC", qty=D("0.01")))

    assert ack.accepted, ack.reason
    assert _fills(venue)[0].fee == _gas_usdc(D(1800))  # ETH/USDT acuan, bukan quote DEX


def test_opening_swap_refused_when_impact_exceeds_slippage_bps(conn: object) -> None:
    venue = _venue(conn, _fake("0.00001"), slippage_bps=50)

    ack = venue.place(_order(qty=D("0.5")))  # 1000 USDC -> impact ~1%

    assert not ack.accepted
    assert "price impact" in ack.reason
    assert "slippage_bps" in ack.reason
    assert _bal(venue, "USDC") == D(10_000)


def test_reducing_swap_uses_emergency_bound(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake, slippage_bps=50, emergency="3")
    _hold(venue, fake, "0.5")
    fake.impact_per_quote = D("0.00001")  # jual 1000 USDC -> ~1%: > 0.5% tetapi < 3%

    assert venue.place(_order("s1", side="sell", qty=D("0.5"), reduce_only=True)).accepted


def test_no_shorts(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake)
    calls = fake.calls()

    ack = venue.place(_order(side="sell", qty=D("0.1")))

    assert not ack.accepted
    assert "no shorts" in ack.reason
    assert fake.calls() == calls  # tidak ada quote untuk order yang pasti ditolak


def test_only_market_swaps(conn: object) -> None:
    ack = _venue(conn, _fake()).place(_order(type="limit", limit_price=D(1900)))

    assert not ack.accepted
    assert "market" in ack.reason


class _NoGas(UniswapV3QuoteSource):
    def swap_quote(self, input_symbol: str, output_symbol: str, amount: Decimal, *,
                   exact_out: bool = False) -> SwapQuote:  # fmt: skip
        quote = super().swap_quote(input_symbol, output_symbol, amount, exact_out=exact_out)
        return SwapQuote(quote.input, quote.output, quote.in_amount, quote.out_amount,
                         quote.price_impact_pct, quote.received_ts)  # fmt: skip


def test_missing_gas_figure_fails_closed(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake, source=_source(fake, None, cls=_NoGas))

    with pytest.raises(VenueError, match="no network fee") as caught:
        venue.place(_order(qty=D("0.01")))
    assert not caught.value.transient


def test_missing_weth_in_registry_fails_closed(conn: object) -> None:
    fake = _fake()
    tokens = {k: v for k, v in TOKENS.items() if k != "WETH"}
    venue = _venue(conn, fake, source=_source(fake, None, tokens))

    with pytest.raises(VenueError, match="native WETH") as caught:
        venue.place(_order(symbol="CBBTC/USDC", qty=D("0.01")))
    assert not caught.value.transient


def test_rpc_failures_map_to_backoff_or_venue_errors(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake)

    fake.statuses = [429]
    calls = fake.calls()
    with pytest.raises(VenueBackoffError):  # jalur order: tanpa retry, tanpa tidur
        venue.place(_order("c2", qty=D("0.01")))
    assert fake.calls() == calls + 1

    fake.tiers = {}
    with pytest.raises(VenueError, match="Uniswap v3 quote failed") as permanent:
        venue.place(_order("c3", qty=D("0.01")))
    assert not permanent.value.transient
    assert venue.get_order("c3") is None  # tidak ada yang tersimpan: aman dikirim ulang


# --- perbaikan review #132 berlaku juga untuk EVM ---------------------------------------------


def test_exhausted_order_lane_is_a_backoff_not_a_venue_error(conn: object) -> None:
    clock = Clock()
    fake = _fake()
    venue = _venue(conn, fake, clock)
    for cid in "ab":  # jalur order RPC publik Base: 10 item / 1 s = 2 quote x 5 item
        assert venue.place(_order(cid, qty=D("0.01"))).accepted
    calls = fake.calls()

    with pytest.raises(VenueBackoffError):  # slot habis: gagal cepat, tidak tidur
        venue.place(_order("c", qty=D("0.01")))
    assert fake.calls() == calls
    clock.advance(1)
    assert venue.place(_order("c", qty=D("0.01"))).accepted


def test_rate_limited_item_holds_the_order_without_a_swap(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake)
    fake.limited_items = {2}  # satu item tier di batch fill kena -32007

    with pytest.raises(VenueBackoffError, match="request limit"):
        venue.place(_order("c", qty=D("0.01")))
    assert venue.get_order("c") is None
    assert _bal(venue, "USDC") == D(10_000)


def test_no_fresh_quote_is_a_backoff(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake, warm=False)

    with pytest.raises(VenueBackoffError):
        venue.place(_order())
    assert fake.calls() == 0  # venue tidak pernah mengambil quote feed sendiri


def test_oversized_exit_fills_the_largest_chunk_within_the_bound(conn: object) -> None:
    fake = _fake("0.00002")  # jual 1 WETH = 2000 USDC -> ~4%
    venue = _venue(conn, fake, emergency="3")
    _hold(venue, fake, "1")

    ack = venue.place(_order("exit", side="sell", qty=D(1), reduce_only=True))

    assert ack.accepted
    assert ack.status == "EXPIRED"  # sebagian terisi, sisanya tidak
    order = venue.get_order("exit")
    assert order is not None
    assert D("0.5") < order.filled_qty < D("0.7")  # 1 x 3/~3.96 x 0.8
    assert _bal(venue, "WETH") == D(1) - order.filled_qty


def test_refused_exit_backs_off_exponentially_without_requests(conn: object) -> None:
    clock = Clock()
    fake = _fake()
    venue = _venue(conn, fake, clock, emergency="3")
    _hold(venue, fake, "0.01")
    fake.impact_per_quote = D("0.04")  # jual 20 USDC -> 80%: potongan muat < min_notional
    _later(venue, clock, 10)

    refused = venue.place(_order("x1", side="sell", qty=D("0.01"), reduce_only=True))
    assert not refused.accepted
    assert "no exit chunk" in refused.reason
    calls = fake.calls()
    with pytest.raises(VenueBackoffError):
        venue.place(_order("x2", side="sell", qty=D("0.01"), reduce_only=True))
    assert fake.calls() == calls  # selama jeda tidak ada permintaan yang memakan budget

    _later(venue, clock, 10)  # > jeda pertama (2 s): dicoba lagi, gagal, jeda berlipat (4 s)
    assert not venue.place(_order("x3", side="sell", qty=D("0.01"), reduce_only=True)).accepted
    clock.advance(3)
    with pytest.raises(VenueBackoffError):
        venue.place(_order("x4", side="sell", qty=D("0.01"), reduce_only=True))

    fake.impact_per_quote = D(0)
    _later(venue, clock, 10)
    assert venue.place(_order("x5", side="sell", qty=D("0.01"), reduce_only=True)).accepted


def test_exit_is_gated_on_price_impact_not_on_a_stale_mid(conn: object) -> None:
    fake = _fake()
    venue = _venue(conn, fake)
    _hold(venue, fake, "0.1")
    fake.tiers = {500: D(1000)}  # crash: mid ter-cache masih 2000

    assert venue.place(_order("crash-exit", side="sell", qty=D("0.1"), reduce_only=True)).accepted
    assert _fills(venue)[-1].price == D(1000)

    fake.tiers = {500: D(3000)}  # pembuka tetap menilai deviasi dari mid ter-cache (2000)
    opening = venue.place(_order("spike-buy", qty=D("0.01")))
    assert not opening.accepted
    assert "price impact" in opening.reason


def test_journal_value_matches_balance_change_exactly(conn: object) -> None:
    fake = FakeBaseRpc(tiers={500: D("2063.31")}, impact_per_quote=D("0.0000001"))
    venue = _venue(conn, fake, slippage_bps=100)

    venue.place(_order("b", qty=D("0.3")))
    buy = _fills(venue)[-1]
    assert D(10_000) - _bal(venue, "USDC") == buy.qty * buy.price + buy.fee
    usdc = _bal(venue, "USDC")
    venue.place(_order("s", side="sell", qty=D("0.3"), reduce_only=True))
    sell = _fills(venue)[-1]
    assert _bal(venue, "USDC") - usdc == sell.qty * sell.price - sell.fee
    assert buy.price == buy.price.quantize(D("1e-12"))
