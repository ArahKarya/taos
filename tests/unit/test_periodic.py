"""`Periodic._due` dengan jam dinding yang melompat (Pi tanpa RTC, review B15 L1)."""

from datetime import UTC, datetime, timedelta

from taos.oms.periodic import Periodic

T0 = datetime(2026, 11, 4, 3, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class _Counter(Periodic):
    def __init__(self, clock: _Clock) -> None:
        super().__init__("test", interval_s=60, clock=clock)
        self.runs = 0

    def tick(self) -> None:
        if self._due():
            self.runs += 1


def test_runs_once_per_interval() -> None:
    clock = _Clock()
    loop = _Counter(clock)

    loop.tick()
    clock.now += timedelta(seconds=59)
    loop.tick()
    clock.now += timedelta(seconds=1)
    loop.tick()

    assert loop.runs == 2


def test_backward_clock_step_does_not_stall_the_loop() -> None:
    """Sebelumnya: jam mundur 1 jam = loop (rekonsiliasi, sinkron, dead-man) diam 1 jam."""
    clock = _Clock()
    loop = _Counter(clock)
    loop.tick()

    clock.now -= timedelta(hours=1)
    loop.tick()  # jalan lagi segera, dan interval dihitung dari waktu baru
    clock.now += timedelta(seconds=30)
    loop.tick()
    clock.now += timedelta(seconds=30)
    loop.tick()

    assert loop.runs == 3
