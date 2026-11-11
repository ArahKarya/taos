"""S2 (PRD 4, F4-6 #72): harga BTC turun cepat.

1. Turun tapi belum menyentuh stop, melewati ambang volatilitas -> mode monitor membangunkan agent.
2. Menyentuh stop -> posisi ditutup oleh stop native venue, tanpa menunggu LLM.
3. Rugi harian menyentuh -3% -> kill switch aktif otomatis dan operator diberi notifikasi.
"""

from collections.abc import Iterator
from contextlib import closing
from datetime import datetime
from decimal import Decimal

import pytest

from taos.config.automation_schema import MonitorConfig
from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import TaosConfig
from taos.domain.types import PriceQuote
from taos.gateway.notifier import Notifier
from taos.journal import db
from taos.oms.pnl import PnlRecorder
from taos.scheduler.monitor import MonitorJob
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal
OPERATOR = 42


@pytest.fixture
def setup() -> Iterator[tuple[ProfilePaths, Stack]]:
    paths = init_profile("demo").paths
    stack = make_stack(
        paths.root,
        daily_loss_pct="3",
        max_order_pct="40",
        max_asset_exposure_pct="40",
        max_gross_exposure_pct="40",
    )
    yield paths, stack
    stack.conn.close()


class Wakes:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, summary: str, prompt: str) -> tuple[bool, str]:
        self.prompts.append(prompt)
        return True, "agent woken"


def _queued(paths: ProfilePaths) -> str:
    with closing(db.open_database(paths.state_db, "state")) as conn:
        rows = conn.execute(
            "SELECT text FROM notify_outbox WHERE chat_id = ? ORDER BY id", (OPERATOR,)
        ).fetchall()
    return "\n".join(str(r[0]) for r in rows)


def test_s2_monitor_wakes_stop_closes_and_daily_loss_kills(
    setup: tuple[ProfilePaths, Stack],
) -> None:
    paths, stack = setup
    config = TaosConfig.model_validate(
        {**stack.config.model_dump(mode="json"),
         "gateway": {"telegram": {"allowed_user_ids": [OPERATOR], "notify_level": "trades"}}}
    )  # fmt: skip
    notifier = Notifier(paths, config, venues=("paper",), clock=stack.clock, interval_s=0)
    recorder = PnlRecorder(stack.oms, interval_s=60, clock=stack.clock)
    wakes = Wakes()

    def quote(_symbol: str) -> PriceQuote:
        return stack.book.quote()

    monitor = MonitorJob(
        paths, MonitorConfig(name="btc", symbols=(SYMBOL,), move_pct=D("1.5")), quote, wakes
    )
    now = datetime(2026, 11, 4, 3, 0)

    recorder.tick()  # ekuitas awal hari
    assert stack.buy("3", stop="97.00").accepted
    stack.tick()
    monitor(now)  # baseline

    # 1. -2%: stop 97 belum tersentuh, ambang monitor 1.5% terlewati -> agent dibangunkan.
    stack.set_price("98.00", "98.02")
    stack.tick()
    monitor(now)
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty > 0
    assert len(wakes.prompts) == 1
    assert "BTC/USDT" in wakes.prompts[0]
    assert "-1.99%" in wakes.prompts[0]  # mid 100 -> 98.01

    # 2. Gap ke 85: stop native venue menutup posisi tanpa LLM (agent tidak dibangunkan lagi).
    stack.set_price("85.00", "85.02")
    stack.tick()
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    assert position.qty == 0
    assert len(wakes.prompts) == 1
    stop_fills = stack.conn.execute(
        "SELECT COUNT(*) FROM orders WHERE role = 'protective_stop' AND status = 'FILLED'"
    ).fetchone()[0]
    guardian = stack.conn.execute(
        "SELECT COUNT(*) FROM guardian_events WHERE event = 'executed'"
    ).fetchone()[0]
    assert (stop_fills, guardian) == (1, 0)  # stop native di venue, bukan guardian

    # 3. Rugi ~4.5% dari 1000 >= 3%: snapshot PnL berikutnya mengaktifkan kill switch (R15).
    stack.tick(61)
    recorder.tick()
    assert stack.killswitch.state().global_mode == "kill"
    notifier.tick()
    queued = _queued(paths)
    assert "Kill switch ON" in queued
    assert "R15" in queued
    assert "Filled" in queued  # fill entry dan stop dilaporkan
    assert not stack.buy("0.1").accepted
    notifier.close()
