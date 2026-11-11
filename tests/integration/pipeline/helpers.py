"""Alat bantu test papan: jam yang bisa dimajukan dan spesifikasi DAG standar."""

from datetime import UTC, datetime, timedelta

from taos.pipeline.model import TaskSpec

START = datetime(2026, 11, 11, 8, 0, tzinfo=UTC)
LEASE = timedelta(minutes=5)


class Clock:
    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


def fan_in(analysts: int = 2, *, tolerate: bool = True) -> list[TaskSpec]:
    """scan -> N analis -> sintesis (bentuk pipeline baku)."""
    keys = [f"a{i}" for i in range(1, analysts + 1)]
    return [
        TaskSpec("scan", "market_scan", {"top": 2}),
        *(TaskSpec(k, "analyst_brief", {"role": "technical_scanner", "pick": i + 1},
                   after=("scan",)) for i, k in enumerate(keys)),
        TaskSpec("final", "synthesis", {}, after=tuple(keys), tolerate_failed=tolerate),
    ]  # fmt: skip
