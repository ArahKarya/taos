"""F6-4 (#106): Risk Engine perps — R10 notional, R11 leverage efektif, R12 jarak likuidasi."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.domain.types import OrderIntent
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal
# Batas spot dilonggarkan agar R10/R11/R12 perps yang diuji (R8/R9 punya test sendiri).
WIDE: dict[str, Any] = {
    "max_order_pct": "100",
    "max_asset_exposure_pct": "400",
    "max_gross_exposure_pct": "400",
    "max_risk_per_trade_pct": "50",
    "daily_loss_pct": "50",
    "max_drawdown_pct": "60",
}


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path, perp=True, **WIDE)
    built.book.depth = D(1_000_000)
    built.refresh()
    yield built
    built.conn.close()


def _open(stack: Stack, side: str, qty: str, stop: str, leverage: str | None = "2") -> Any:
    intent = OrderIntent(venue="paper", symbol=SYMBOL, side=side, type="market", qty=D(qty),  # type: ignore[arg-type]
                         attached_stop_loss=D(stop), created_at=stack.clock(),
                         leverage=D(leverage) if leverage else None)  # fmt: skip
    return stack.oms.submit(intent)


def _failed(result: Any) -> str | None:
    return result.decision.failed_check


def test_perp_gross_exposure_allows_up_to_100_pct_notional(stack: Stack) -> None:
    # Spot dibatasi 30%; perps 100% notional (PRD 8.2).
    assert _open(stack, "sell", "5", "103").accepted  # ~500 notional dari ekuitas 1000
    refused = _open(stack, "sell", "6", "103")

    assert _failed(refused) == "R10"


def test_effective_leverage_cannot_exceed_the_limit(tmp_path: Path) -> None:
    stack = make_stack(tmp_path, perp=True, max_gross_exposure_perp_pct="400", **WIDE)
    stack.book.depth = D(1_000_000)
    stack.refresh()
    try:
        for _ in range(3):  # R8: satu order <= 100% ekuitas; tiga order ~2.7x efektif
            assert _open(stack, "sell", "9", "103", leverage="3").accepted
        refused = _open(stack, "sell", "4", "103", leverage="3")  # -> ~3.1x

        assert _failed(refused) == "R11"
    finally:
        stack.conn.close()


def test_stop_beyond_the_liquidation_price_is_refused(stack: Stack) -> None:
    refused = _open(stack, "sell", "0.1", "160", leverage="3")  # likuidasi short ~133

    assert _failed(refused) == "R12"
    assert "beyond the liquidation price" in refused.reason


def test_liquidation_too_close_for_the_volatility_is_refused(stack: Stack) -> None:
    stack.market.atrs[SYMBOL] = D(4)  # ATR harian ~19.6; 3x ~58.8 > jarak likuidasi 3x (~33)
    refused = _open(stack, "sell", "0.1", "110", leverage="3")
    calm = _open(stack, "sell", "0.1", "110", leverage="1")  # likuidasi ~200: jauh

    assert _failed(refused) == "R12"
    assert calm.accepted


def test_missing_atr_fails_closed(stack: Stack) -> None:
    stack.market.atrs.pop(SYMBOL)

    refused = _open(stack, "sell", "0.1", "103")

    assert _failed(refused) in {"R12", "R18"}
    assert not refused.accepted


def test_long_stop_must_sit_above_liquidation(stack: Stack) -> None:
    refused = _open(stack, "buy", "0.1", "60", leverage="3")  # likuidasi long ~67

    assert _failed(refused) == "R12"


def test_strategy_overrides_can_only_tighten_perp_limits(stack: Stack) -> None:
    with pytest.raises(ValueError, match="loosen"):
        stack.oms.register_strategy("s1", {"max_leverage": D(5)})
    stack.oms.register_strategy("s2", {"max_leverage": D(2), "liquidation_atr_mult": D(4)})


# --- review silang #112 -------------------------------------------------------------------


def test_trusted_close_passes_even_if_leverage_limit_was_lowered(stack: Stack) -> None:
    assert _open(stack, "sell", "0.1", "103", leverage="3").accepted
    stack.oms.register_strategy("tight", {"max_leverage": D(2)})  # tidak memengaruhi profil
    close = OrderIntent(venue="paper", symbol=SYMBOL, side="buy", type="market", qty=D("0.1"),
                        reduce_only=True, origin="guardian", leverage=D(3),
                        created_at=stack.clock())  # fmt: skip
    stack.oms.cancel_reducing("paper", SYMBOL)

    result = stack.oms.submit(close, role="close")

    assert result.accepted, result.reason


def test_adding_with_a_different_leverage_is_refused(stack: Stack) -> None:
    assert _open(stack, "sell", "0.1", "103", leverage="2").accepted

    refused = _open(stack, "sell", "0.1", "103", leverage="3")

    assert _failed(refused) == "R11"
    assert "differs from the open position" in refused.reason


def test_adding_uses_the_projected_average_entry(stack: Stack) -> None:
    # Long 2x di 150 (likuidasi ~75.75). Harga turun ke 100, menambah 0.5 di 100: rata-rata
    # ~108.3 -> likuidasi ~54.7. Stop 52 aman untuk entry 100 sendirian (likuidasi ~50.5),
    # tetapi berada di luar likuidasi posisi gabungan: ditolak.
    stack.set_price("149.99", "150.01")
    stack.tick()
    assert _open(stack, "buy", "0.1", "80", leverage="2").accepted
    stack.set_price("99.99", "100.01")
    stack.tick()

    refused = _open(stack, "buy", "0.5", "52", leverage=None)

    assert _failed(refused) == "R12"
    assert "beyond the liquidation price" in refused.reason


def test_zero_atr_fails_closed(stack: Stack) -> None:
    stack.market.atrs[SYMBOL] = D(0)

    refused = _open(stack, "sell", "0.1", "103")

    assert not refused.accepted
