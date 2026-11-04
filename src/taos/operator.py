"""Aksi operator untuk CLI: kill, panic, resume, status (S3, FR-CLI-01).

Status kill switch disimpan di trades.db sehingga berlaku untuk proses mana pun. Jika `taos run`
sedang berjalan, proses itu menegakkannya dalam <= 1 detik. Jika tidak, `panic` dieksekusi langsung
dari CLI (mode darurat) agar posisi tetap bisa ditutup.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from taos.config.loader import load_config
from taos.config.profile import profile_paths
from taos.journal import db
from taos.marketdata.source import MarketDataSource
from taos.oms.journal import OmsJournal
from taos.oms.panic import enforce, open_positions
from taos.risk.killswitch import KillSwitchStore
from taos.runtime import ProfileBusyError, build_paper_runtime, profile_lock, running_pid

OPERATOR_ACTOR = "operator:cli"


@dataclass(frozen=True)
class PanicOutcome:
    delegated_to_pid: int | None
    cancelled: int = 0
    closed: int = 0
    remaining_positions: int = 0


@dataclass(frozen=True)
class Status:
    global_mode: str | None
    venue_modes: dict[str, str]
    positions: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    open_orders: int = 0
    running_pid: int | None = None


def _check_venue(profile: str, venue: str | None) -> None:
    if venue is None:
        return
    config = load_config(profile_paths(profile).config)
    if venue not in config.venues:
        known = ", ".join(sorted(config.venues))
        raise ValueError(f"unknown venue {venue!r}; configured venues: {known}")


def _store(profile: str) -> tuple[KillSwitchStore, Callable[[], None]]:
    paths = profile_paths(profile)
    connection = db.open_database(paths.trades_db, "trades")
    return KillSwitchStore(connection), connection.close


def kill(profile: str, venue: str | None = None) -> None:
    _check_venue(profile, venue)
    store, close = _store(profile)
    try:
        store.activate(mode="kill", trigger="operator", actor=OPERATOR_ACTOR, venue=venue)
    finally:
        close()


def resume(profile: str, venue: str | None = None) -> None:
    """Tanpa `--venue`: matikan global DAN semua kill per-venue (mis. dari pemutus sirkuit)."""
    _check_venue(profile, venue)
    store, close = _store(profile)
    try:
        if venue is not None:
            store.deactivate(actor=OPERATOR_ACTOR, venue=venue)
            return
        state = store.state()
        if state.global_mode is not None:
            store.deactivate(actor=OPERATOR_ACTOR)
        for scoped in state.venues:
            store.deactivate(actor=OPERATOR_ACTOR, venue=scoped)
    finally:
        close()


def panic(
    profile: str, venue: str | None = None, *, source: MarketDataSource | None = None
) -> PanicOutcome:
    _check_venue(profile, venue)
    store, close = _store(profile)
    try:
        store.activate(mode="panic", trigger="operator", actor=OPERATOR_ACTOR, venue=venue)
    finally:
        close()
    paths = profile_paths(profile)
    try:
        with profile_lock(paths):
            return _panic_directly(profile, source)
    except ProfileBusyError:
        # `taos run` memegang lock profil dan menegakkan panic dalam <= 1 detik.
        return PanicOutcome(delegated_to_pid=running_pid(paths))


def _panic_directly(profile: str, source: MarketDataSource | None) -> PanicOutcome:
    """Mode darurat: tidak ada proses yang menegakkan, jalankan sendiri sekarang."""
    runtime = build_paper_runtime(
        profile, source=source, with_cache=False, reconcile_on_start=False
    )
    try:
        runtime.feed.poll_once()  # gagal pun tidak masalah: origin operator melewati R4/R7/R13
        result = enforce(runtime.oms)
        remaining = open_positions(runtime.oms)
        return PanicOutcome(None, result.cancelled, result.closed, remaining)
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
