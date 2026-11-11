"""FR-CLI-04: pesan shutdown jujur soal stop guardian, dan opsi batalkan order pembuka."""

from decimal import Decimal

from taos.config.schema import TaosConfig
from taos.domain.types import Position
from taos.shutdown import ShutdownWarning, shutdown_lines

D = Decimal


def _pos(symbol: str, mode: str | None, qty: str = "0.1") -> Position:
    return Position(
        venue="paper", symbol=symbol, qty=D(qty), avg_entry=D(100),
        stop_price=D(97) if mode else None, stop_mode=mode,  # type: ignore[arg-type]
    )  # fmt: skip


def test_no_positions() -> None:
    lines = shutdown_lines(())

    assert lines[-1] == "Stopped. No open positions."


def test_native_stops_keep_the_reassuring_line() -> None:
    lines = shutdown_lines((_pos("BTC/USDT", "native"),))

    assert lines == ("Stopped. Open positions keep their protective stops at the venue.",)


def test_guardian_stops_are_called_out_as_inactive() -> None:
    lines = shutdown_lines((_pos("BTC/USDT", "native"), _pos("SOL/USDT", "guardian")))
    text = "\n".join(lines)

    assert "SOL/USDT" in text
    assert "NOT active while TAOS is down" in text
    assert "keep their protective stops" not in text  # tidak menenangkan untuk semuanya
    assert "BTC/USDT" in text  # yang native tetap disebut terlindungi
    assert lines[-1].startswith("Stopped.")
    assert "1 position" in lines[-1]


def test_positions_without_any_stop_are_also_warned() -> None:
    text = "\n".join(shutdown_lines((_pos("ETH/USDT", None),)))

    assert "ETH/USDT" in text
    assert "no stop" in text


def test_warning_is_sent_as_notice_only_when_something_is_unprotected() -> None:
    sent: list[str] = []
    guarded = ShutdownWarning(lambda: (_pos("SOL/USDT", "guardian"),), notify=sent.append)
    guarded.capture()
    safe = ShutdownWarning(lambda: (_pos("BTC/USDT", "native"),), notify=sent.append)
    safe.capture()

    assert len(sent) == 1
    assert "SOL/USDT" in sent[0]
    assert "NOT active" in sent[0]
    assert guarded.lines[-1].startswith("Stopped.")


def test_capture_never_raises() -> None:
    def boom() -> tuple[Position, ...]:
        raise RuntimeError("journal closed")

    def bad_notify(_text: str) -> None:
        raise RuntimeError("outbox gone")

    broken = ShutdownWarning(boom, notify=None)
    broken.capture()
    noisy = ShutdownWarning(lambda: (_pos("SOL/USDT", "guardian"),), notify=bad_notify)
    noisy.capture()

    assert "could not be read" in broken.lines[-1]
    assert "NOT active" in "\n".join(noisy.lines)


def test_lines_before_capture_fall_back_to_a_neutral_message() -> None:
    assert ShutdownWarning(lambda: (), notify=None).lines == ("Stopped.",)


def test_cancel_open_entries_is_off_by_default() -> None:
    assert TaosConfig().shutdown.cancel_open_entries is False
    on = TaosConfig.model_validate({"shutdown": {"cancel_open_entries": True}})
    assert on.shutdown.cancel_open_entries is True
