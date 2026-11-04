"""Aksi operator untuk CLI: kill, panic, resume, status (S3, FR-CLI-01).

Status kill switch disimpan di trades.db sehingga berlaku untuk proses mana pun. Jika `taos run`
sedang berjalan, proses itu menegakkannya dalam <= 1 detik. Jika tidak, `panic` dieksekusi langsung
dari CLI (mode darurat) agar posisi tetap bisa ditutup.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from taos.config.profile import profile_paths
from taos.journal import db
from taos.marketdata.source import MarketDataSource
from taos.oms.journal import OmsJournal
from taos.oms.panic import enforce
from taos.risk.killswitch import KillSwitchStore
from taos.runtime import build_paper_runtime, running_pid

OPERATOR_ACTOR = "operator:cli"


@dataclass(frozen=True)
class PanicOutcome:
    delegated_to_pid: int | None
    cancelled: int = 0
    closed: int = 0


@dataclass(frozen=True)
class Status:
    global_mode: str | None
    venue_modes: dict[str, str]
    positions: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    open_orders: int = 0
    running_pid: int | None = None


def _store(profile: str) -> tuple[KillSwitchStore, Callable[[], None]]:
    paths = profile_paths(profile)
    connection = db.open_database(paths.trades_db, "trades")
    return KillSwitchStore(connection), connection.close


def kill(profile: str, venue: str | None = None) -> None:
    store, close = _store(profile)
    try:
        store.activate(mode="kill", trigger="operator", actor=OPERATOR_ACTOR, venue=venue)
    finally:
        close()


def resume(profile: str, venue: str | None = None) -> None:
    store, close = _store(profile)
    try:
        store.deactivate(actor=OPERATOR_ACTOR, venue=venue)
    finally:
        close()


def panic(
    profile: str, venue: str | None = None, *, source: MarketDataSource | None = None
) -> PanicOutcome:
    store, close = _store(profile)
    try:
        store.activate(mode="panic", trigger="operator", actor=OPERATOR_ACTOR, venue=venue)
    finally:
        close()
    pid = running_pid(profile_paths(profile))
    if pid is not None:
        return PanicOutcome(delegated_to_pid=pid)
    # Mode darurat: tidak ada proses yang menegakkan, jalankan sendiri sekarang.
    runtime = build_paper_runtime(
        profile, source=source, with_cache=False, reconcile_on_start=False
    )
    try:
        runtime.feed.poll_once()  # gagal pun tidak masalah: origin operator melewati R4/R7/R13
        runtime.oms.sync()
        result = enforce(runtime.oms)
        return PanicOutcome(None, result.cancelled, result.closed)
    finally:
        runtime.close()


def status(profile: str) -> Status:
    paths = profile_paths(profile)
    connection = db.open_database(paths.trades_db, "trades")
    try:
        state = KillSwitchStore(connection).state()
        journal = OmsJournal(connection)
        positions = [
            {
                "venue": p.venue,
                "symbol": p.symbol,
                "qty": format(p.qty.normalize(), "f"),
                "avg_entry": format(p.avg_entry.normalize(), "f"),
                "stop": format(p.stop_price.normalize(), "f") if p.stop_price else "-",
                "stop_mode": p.stop_mode or "-",
            }
            for p in journal.positions()
        ]
        return Status(
            global_mode=state.global_mode,
            venue_modes=dict(state.venues),
            positions=positions,
            open_orders=len(journal.active_orders()),
            running_pid=running_pid(paths),
        )
    finally:
        connection.close()
