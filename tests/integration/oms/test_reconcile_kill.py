"""PRD 8.3 butir 4: selisih rekonsiliasi non-dust yang tidak selesai dalam 5 menit -> kill switch.

Status rekonsiliasi diskrip lewat `run` palsu yang mencatat baris `reconciliations` seperti
`reconcile()`; satu test memakai rekonsiliasi sungguhan (saldo BTC tak dikenal).
"""

import logging
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from taos.oms.oms import Oms
from taos.oms.reconcile import ReconcileLoop, ReconcileStatus
from taos.oms.reconcile_kill import RECONCILE_KILL_AFTER_S, RECONCILE_KILL_TRIGGER
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal
INTERVAL = 60


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    built = make_stack(tmp_path)
    yield built
    built.conn.close()


class Script:
    """`run` untuk ReconcileLoop: mencatat status berikutnya ke journal seperti `reconcile()`."""

    def __init__(self) -> None:
        self.next: ReconcileStatus = "ok"

    def __call__(self, oms: Oms) -> ReconcileStatus:
        oms.journal.record_reconciliation(oms.venue.name, self.next, [], [])
        return self.next


def _loop(stack: Stack, script: Callable[[Oms], ReconcileStatus], **kwargs: int) -> ReconcileLoop:
    return ReconcileLoop(stack.oms, clock=stack.clock, run=script, interval_s=INTERVAL, **kwargs)


def _run(stack: Stack, loop: ReconcileLoop, script: Script, statuses: list[str]) -> None:
    """Satu putaran per status, masing-masing 60 detik setelah yang sebelumnya."""
    for status in statuses:
        script.next = status  # type: ignore[assignment]
        assert loop.tick() == status
        stack.clock.advance(INTERVAL)


def _kill_events(stack: Stack) -> list[tuple[str, str, str]]:
    rows = stack.conn.execute(
        "SELECT action, trigger, actor FROM kill_switch_events ORDER BY rowid"
    ).fetchall()
    return [tuple(r) for r in rows]


def test_default_threshold_is_five_minutes() -> None:
    assert RECONCILE_KILL_AFTER_S == 300
    assert RECONCILE_KILL_TRIGGER == "reconcile:unresolved"


def test_mismatch_unresolved_for_five_minutes_kills(stack: Stack) -> None:
    script = Script()
    loop = _loop(stack, script)

    _run(stack, loop, script, ["mismatch"] * 5)  # t = 0..240 s
    assert stack.killswitch.state().global_mode is None
    _run(stack, loop, script, ["mismatch"])  # t = 300 s

    assert stack.killswitch.state().global_mode == "kill"
    assert _kill_events(stack) == [("on", RECONCILE_KILL_TRIGGER, "system")]


def test_ok_resets_the_timer(stack: Stack) -> None:
    script = Script()
    loop = _loop(stack, script)

    _run(stack, loop, script, ["mismatch"] * 4 + ["ok"] + ["mismatch"] * 5)

    assert stack.killswitch.state().global_mode is None


def test_dust_only_never_triggers_and_resets_the_timer(stack: Stack) -> None:
    script = Script()
    loop = _loop(stack, script)

    _run(stack, loop, script, ["dust_only"] * 10)
    _run(stack, loop, script, ["mismatch"] * 4 + ["dust_only"] + ["mismatch"] * 5)

    assert stack.killswitch.state().global_mode is None


def test_errors_alone_never_trigger(stack: Stack) -> None:
    script = Script()
    loop = _loop(stack, script)

    _run(stack, loop, script, ["error"] * 10)

    assert stack.killswitch.state().global_mode is None


def test_errors_do_not_reset_an_open_episode(stack: Stack) -> None:
    """Rekonsiliasi gagal tidak membuktikan selisihnya selesai; hanya mismatch yang memicu."""
    script = Script()
    loop = _loop(stack, script)

    _run(stack, loop, script, ["mismatch"] + ["error"] * 4)
    assert stack.killswitch.state().global_mode is None
    _run(stack, loop, script, ["mismatch"])  # t = 300 s, diamati lagi

    assert stack.killswitch.state().global_mode == "kill"


def test_error_streak_does_not_suppress_the_timeout(stack: Stack) -> None:
    """Review B15 L2: rekonsiliasi yang terus gagal tidak boleh menahan kill 5 menit."""
    script = Script()
    loop = _loop(stack, script)

    _run(stack, loop, script, ["mismatch"] + ["error"] * 4)  # t = 0..240 s
    assert stack.killswitch.state().global_mode is None
    _run(stack, loop, script, ["error"])  # t = 300 s

    assert stack.killswitch.state().global_mode == "kill"


def test_operator_resume_starts_a_fresh_window(stack: Stack) -> None:
    script = Script()
    loop = _loop(stack, script)
    _run(stack, loop, script, ["mismatch"] * 6)
    assert stack.killswitch.state().global_mode == "kill"

    stack.killswitch.deactivate(actor="operator:cli")
    _run(stack, loop, script, ["mismatch"] * 5)  # selisih yang sama, 0..240 s setelah resume
    assert stack.killswitch.state().global_mode is None
    _run(stack, loop, script, ["mismatch"])  # 300 s setelah mismatch pertama sesudah resume

    assert stack.killswitch.state().global_mode == "kill"
    assert [e[0] for e in _kill_events(stack)] == ["on", "off", "on"]


def test_active_kill_is_not_stacked_or_downgraded(stack: Stack) -> None:
    stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")
    script = Script()
    loop = _loop(stack, script)

    _run(stack, loop, script, ["mismatch"] * 8)

    assert stack.killswitch.state().global_mode == "panic"
    assert len(_kill_events(stack)) == 1


def test_first_mismatch_survives_a_restart(stack: Stack, tmp_path: Path) -> None:
    script = Script()
    _run(stack, _loop(stack, script), script, ["mismatch"] * 4)  # t = 0..180 s

    restarted = make_stack(tmp_path, reuse=stack)
    try:
        restarted.clock.advance(INTERVAL)  # t = 300 s: proses mati sebentar
        loop = _loop(restarted, script)
        _run(restarted, loop, script, ["mismatch"])
        mode = restarted.killswitch.state().global_mode
    finally:
        restarted.conn.close()

    assert mode == "kill"


def test_threshold_is_configurable(stack: Stack) -> None:
    script = Script()
    loop = _loop(stack, script, kill_after_s=120)

    _run(stack, loop, script, ["mismatch"] * 3)  # t = 0, 60, 120 s

    assert stack.killswitch.state().global_mode == "kill"


def test_real_unknown_balance_kills_after_five_minutes_and_exits_still_work(
    stack: Stack,
) -> None:
    stack.venue.seed_balance("BTC", D("0.5"))  # deposit di luar TAOS: selisih non-dust
    assert stack.buy("0.1").accepted
    loop = ReconcileLoop(stack.oms, clock=stack.clock, interval_s=INTERVAL)

    for _ in range(6):
        assert loop.tick() == "mismatch"
        stack.tick(INTERVAL)

    assert stack.killswitch.state().global_mode == "kill"
    assert stack.buy("0.01").decision.failed_check == "R1"
    closed = stack.oms.close_position("paper", SYMBOL, origin="agent", reason="exit")
    assert closed is not None
    assert closed.decision.approved, closed.reason


def test_failure_in_the_timeout_check_is_logged_not_raised(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> object:
        raise RuntimeError("db gone")

    script = Script()
    loop = _loop(stack, script)
    monkeypatch.setattr(stack.killswitch, "state", broken)
    script.next = "mismatch"

    with caplog.at_level(logging.ERROR, logger="taos.oms"):
        assert loop.tick() == "mismatch"

    assert "reconcile timeout check failed" in caplog.text
    # R5 tetap menolak order pembuka: fail-closed tanpa bergantung pada pemeriksaan ini.
    assert stack.journal.reconciliation_ok("paper") is False
