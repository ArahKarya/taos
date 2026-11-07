"""risk_overrides strategi dievaluasi oleh engine yang lebih ketat (PRD 11.4, B11/B12)."""

from decimal import Decimal
from pathlib import Path

import pytest

from tests.integration.oms.stack import make_stack

D = Decimal


def test_strategy_intent_uses_tightened_limits(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        strategy_id = stack.journal.ensure_strategy("ema-trend-4h", "1.0.0", created_by="operator")
        stack.oms.register_strategy(strategy_id, {"max_order_pct": D("0.5")})

        plain = stack.buy("0.1")  # ~1% ekuitas: lolos batas profil
        tight = stack.buy("0.1", strategy_id=strategy_id)

        assert plain.decision.approved
        assert not tight.decision.approved
        assert tight.decision.failed_check is not None
        row = stack.conn.execute(
            "SELECT config_hash FROM risk_decisions d JOIN order_intents i ON i.id = d.intent_id"
            " WHERE i.strategy_id = ?",
            (strategy_id,),
        ).fetchone()
        assert row[0].endswith(f"+{strategy_id}")
    finally:
        stack.conn.close()


def test_loosening_override_is_refused(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        with pytest.raises(ValueError, match="loosen"):
            stack.oms.register_strategy("s1", {"max_order_pct": D(99)})
    finally:
        stack.conn.close()


def test_ensure_strategy_is_idempotent(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        first = stack.journal.ensure_strategy("x", "1.0.0", created_by="operator")
        again = stack.journal.ensure_strategy("x", "1.0.0", created_by="operator")
        other = stack.journal.ensure_strategy("x", "1.1.0", created_by="operator")

        assert first == again
        assert other != first
    finally:
        stack.conn.close()


def test_position_inherits_strategy_and_close_links_signal(tmp_path: Path) -> None:
    from taos.oms.journal import SignalRecord  # noqa: PLC0415

    stack = make_stack(tmp_path)
    try:
        strategy_id = stack.journal.ensure_strategy("s", "1.0.0", created_by="operator")
        stack.buy("0.1", strategy_id=strategy_id)
        position = stack.journal.position("paper", "BTC/USDT")
        assert position is not None
        assert position.strategy_id == strategy_id

        signal_id = stack.journal.record_signal(
            SignalRecord(strategy_id, "BTC/USDT", "paper", "flat", "k1", rationale="exit")
        )
        assert signal_id is not None
        assert (
            stack.journal.record_signal(
                SignalRecord(strategy_id, "BTC/USDT", "paper", "flat", "k1")
            )
            is None
        )  # idempotency key per candle
        result = stack.oms.close_position(
            "paper", "BTC/USDT", origin="agent", reason="exit", signal_id=signal_id
        )

        assert result is not None
        assert result.accepted
        row = stack.conn.execute(
            "SELECT i.signal_id, i.strategy_id FROM order_intents i JOIN orders o"
            " ON o.intent_id = i.id WHERE o.role = 'close'"
        ).fetchone()
        assert row == (signal_id, strategy_id)
    finally:
        stack.conn.close()


# --- review silang #48: kepemilikan posisi berpindah setelah flat ---------------------------


def _flatten(stack: object) -> None:
    stack.set_price("90", "90.02")  # type: ignore[attr-defined]
    stack.tick()  # type: ignore[attr-defined]
    stack.set_price("99.99", "100.01")  # type: ignore[attr-defined]


def test_owner_resets_when_flat_then_operator_reopens(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        strategy_id = stack.journal.ensure_strategy("a", "1.0.0", created_by="operator")
        stack.buy("0.1", strategy_id=strategy_id)
        _flatten(stack)  # stop tersentuh
        stack.buy("0.1")  # operator membuka posisi baru

        position = stack.journal.position("paper", "BTC/USDT")
        assert position is not None
        assert position.qty > 0
        assert position.strategy_id is None
    finally:
        stack.conn.close()


def test_strategy_owns_position_reopened_after_operator(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    try:
        stack.buy("0.1")
        _flatten(stack)
        strategy_id = stack.journal.ensure_strategy("a", "1.0.0", created_by="operator")
        stack.buy("0.1", strategy_id=strategy_id)

        position = stack.journal.position("paper", "BTC/USDT")
        assert position is not None
        assert position.strategy_id == strategy_id
    finally:
        stack.conn.close()
