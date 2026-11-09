"""Aksi operator untuk CLI: kill, panic, resume, status (S3, FR-CLI-01).

Status kill switch disimpan di trades.db sehingga berlaku untuk proses mana pun. Jika `taos run`
sedang berjalan, proses itu menegakkannya dalam <= 1 detik. Jika tidak, `panic` dieksekusi langsung
dari CLI (mode darurat) agar posisi tetap bisa ditutup.
"""

import dataclasses
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from taos.config.loader import load_config
from taos.config.profile import profile_paths
from taos.domain.types import Balance
from taos.journal import db
from taos.live_runtime import LIVE_MODES, ClientFactory, build_live_runtime
from taos.marketdata.source import MarketDataSource
from taos.oms.journal import OmsJournal
from taos.oms.oms import Oms
from taos.oms.panic import enforce, open_positions
from taos.risk.killswitch import KillSwitchStore
from taos.risk.snapshot import KillMode
from taos.rpc.client import DaemonUnavailableError, NoDaemonError, RemoteError, call
from taos.rpc.server import socket_path
from taos.runtime import (
    ProfileBusyError,
    RuntimeConfigError,
    build_paper_runtime,
    profile_lock,
    running_pid,
)
from taos.venues.binance_setup import build_client

OPERATOR_ACTOR = "operator:cli"


@dataclass(frozen=True)
class PanicOutcome:
    delegated_to_pid: int | None
    cancelled: int = 0
    closed: int = 0
    remaining_positions: int = 0
    via_daemon: bool = False
    unconfirmed: str = ""


@dataclass(frozen=True)
class KillOutcome:
    via_daemon: bool
    cancelled: int = 0
    # Daemon hidup tetapi tidak mengonfirmasi: kill sudah tercatat, penegakan menunggu daemon.
    unconfirmed: str = ""


# Panic menutup posisi di venue (jaringan): beri waktu lebih; lewat batas -> jalur DB/delegasi.
PANIC_RPC_TIMEOUT_S = 20


@dataclass(frozen=True)
class Status:
    global_mode: str | None
    venue_modes: dict[str, str]
    positions: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    open_orders: int = 0
    running_pid: int | None = None
    reconciliation: dict[str, dict[str, object]] = field(
        default_factory=dict[str, dict[str, object]]
    )
    via_daemon: bool = False
    daemon: dict[str, object] | None = None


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


def kill(profile: str, venue: str | None = None) -> KillOutcome:
    """Kill SELALU dicatat di DB dulu (tidak bisa hilang); daemon yang hidup lalu diminta
    menegakkannya seketika. Kegagalan RPC tidak pernah membatalkan kill (review #74, H1)."""
    _check_venue(profile, venue)
    _record(profile, "kill", venue)
    try:
        result = _rpc(profile, "kill", venue)
    except _RpcFailedError as exc:
        return KillOutcome(via_daemon=False, unconfirmed=_unconfirmed(exc))
    return KillOutcome(via_daemon=True, cancelled=_int(result.get("cancelled")))


def _record(profile: str, mode: KillMode, venue: str | None) -> None:
    store, close = _store(profile)
    try:
        store.activate(mode=mode, trigger="operator", actor=OPERATOR_ACTOR, venue=venue)
    finally:
        close()


class _RpcFailedError(Exception):
    """Daemon tidak ada (`reached=False`), atau ada tetapi tidak menjawab / menjawab error."""

    def __init__(self, message: str, *, reached: bool) -> None:
        super().__init__(message)
        self.reached = reached


def _rpc(profile: str, method: str, venue: str | None, *, timeout_s: int = 5) -> dict[str, object]:
    params: dict[str, object] = {"venue": venue} if venue is not None else {}
    try:
        return call(socket_path(profile_paths(profile)), method, params, timeout_s=timeout_s)
    except NoDaemonError as exc:
        raise _RpcFailedError(str(exc), reached=False) from None
    except (DaemonUnavailableError, RemoteError) as exc:
        raise _RpcFailedError(str(exc), reached=True) from None


def _unconfirmed(exc: _RpcFailedError) -> str:
    """Pesan jujur: tanpa socket (tanpa daemon, atau daemon tanpa RPC yang monitornya membaca DB)
    tidak ada yang perlu dikonfirmasi; daemon yang terjangkau tetapi gagal menjawab menegakkan
    status DB begitu responsif."""
    if not exc.reached:
        return ""
    return f"the running daemon did not confirm ({exc}); it enforces the journal when responsive"


def _int(value: object) -> int:
    return value if isinstance(value, int) else 0


def resume(profile: str, venue: str | None = None) -> None:
    """Tanpa `--venue`: matikan global DAN semua kill per-venue (mis. dari pemutus sirkuit)."""
    _check_venue(profile, venue)
    try:
        _rpc(profile, "resume", venue)
        return
    except _RpcFailedError:
        pass  # resume lewat DB: daemon membaca status kill switch dari DB tiap snapshot
    store, close = _store(profile)
    try:
        resume_in(store, venue, actor=OPERATOR_ACTOR)
    finally:
        close()


def resume_in(store: KillSwitchStore, venue: str | None, *, actor: str) -> None:
    """Dipakai CLI dan daemon (RPC/gateway): tanpa venue, semua scope dimatikan."""
    if venue is not None:
        store.deactivate(actor=actor, venue=venue)
        return
    state = store.state()
    if state.global_mode is not None:
        store.deactivate(actor=actor)
    for scoped in state.venues:
        store.deactivate(actor=actor, venue=scoped)


class PanicNotExecutedError(RuntimeError):
    """Panic aktif di DB tetapi tidak bisa dieksekusi langsung (venue tak terjangkau, dsb.)."""


def panic(
    profile: str,
    venue: str | None = None,
    *,
    source: MarketDataSource | None = None,
    client_factory: ClientFactory = build_client,
) -> PanicOutcome:
    _check_venue(profile, venue)
    _record(profile, "panic", venue)  # dulu, agar panic tidak bisa hilang (review #74, H1)
    try:
        result = _rpc(profile, "panic", venue, timeout_s=PANIC_RPC_TIMEOUT_S)
    except _RpcFailedError as exc:
        unconfirmed = _unconfirmed(exc)
    else:
        return PanicOutcome(
            delegated_to_pid=None, cancelled=_int(result.get("cancelled")),
            closed=_int(result.get("closed")),
            remaining_positions=_int(result.get("remaining_positions")), via_daemon=True,
        )  # fmt: skip
    paths = profile_paths(profile)
    try:
        with profile_lock(paths):
            return _panic_directly(profile, source, client_factory)
    except ProfileBusyError:
        # Daemon memegang profil tetapi tidak mengonfirmasi lewat RPC: monitornya menegakkan
        # panic dari DB begitu responsif. Pesan tidak boleh menjanjikan "1 detik" (#74, M2).
        return PanicOutcome(delegated_to_pid=running_pid(paths), unconfirmed=unconfirmed)


def _panic_directly(
    profile: str, source: MarketDataSource | None, client_factory: ClientFactory
) -> PanicOutcome:
    """Mode darurat: tidak ada proses yang menegakkan, jalankan sendiri sekarang.

    Runtime mengikuti mode profil: profil live ditutup di venue live, bukan di paper venue
    (review silang #62). Bila venue tak bisa dirakit, operator diberi tahu dengan jelas bahwa
    panic aktif tetapi BELUM dieksekusi.
    """
    config = load_config(profile_paths(profile).config)
    try:
        if config.mode in LIVE_MODES:
            runtime, _note = build_live_runtime(
                profile, config=config, client_factory=client_factory, source=source,
                with_cache=False, reconcile_on_start=False,
            )  # fmt: skip
        else:
            runtime = build_paper_runtime(
                profile, source=source, with_cache=False, reconcile_on_start=False, config=config
            )
    except RuntimeConfigError as exc:
        raise PanicNotExecutedError(
            f"panic is ON but NOT executed ({exc}); open positions are protected only by their"
            " native stops. Fix the problem and run taos panic again."
        ) from None
    try:
        runtime.feed.poll_once()  # gagal pun tidak masalah: origin operator melewati R4/R7/R13
        result = enforce(runtime.oms)
        remaining = open_positions(runtime.oms)
        return PanicOutcome(None, result.cancelled, result.closed, remaining)
    finally:
        runtime.close()


@dataclass(frozen=True)
class BaselineProposal:
    venue: str
    current: dict[str, Decimal]
    proposed: dict[str, Decimal]
    relevant: frozenset[str]
    applied: bool


def baseline(
    profile: str, *, accept: bool = False, client_factory: ClientFactory = build_client
) -> BaselineProposal:
    """Baseline saldo milik operator (B22). Usulan baru = saldo sekarang dikurangi bagian TAOS:
    posisi + dust untuk aset base, kas TAOS (alokasi + realized - biaya posisi) untuk mata uang
    dasar. Hanya diterapkan dengan `accept` dan saat `taos run` tidak berjalan."""
    paths = profile_paths(profile)
    config = load_config(paths.config)
    if config.mode not in LIVE_MODES:
        raise ValueError("baseline applies to shadow/live_micro profiles only")
    try:
        with profile_lock(paths):
            runtime, _note = build_live_runtime(
                profile, config=config, client_factory=client_factory, with_cache=False,
                reconcile_on_start=False,
            )  # fmt: skip
            try:
                return _baseline(runtime.oms, config.base_currency, config.equity_allocation,
                                 accept=accept)  # fmt: skip
            finally:
                runtime.close()
    except ProfileBusyError:
        raise ValueError(
            "stop 'taos run' for this profile first, then accept the baseline"
        ) from None


def _baseline(oms: Oms, quote: str, allocation: Decimal, *, accept: bool) -> BaselineProposal:
    name = oms.venue.name
    with oms.lock:
        current = oms.journal.external_balances(name) or {}
        balances = oms.venue.balances()
        positions = [p for p in oms.journal.positions() if p.venue == name and p.qty > 0]
        owned: dict[str, Decimal] = {}
        for symbol in oms.builder.symbols():
            base = oms.venue.market_rules(symbol).base
            position = next((p for p in positions if p.symbol == symbol), None)
            owned[base] = (position.qty if position else Decimal(0)) + oms.journal.dust_qty(
                name, symbol
            )
        cost = sum((p.qty * p.avg_entry for p in positions), Decimal(0))
        owned[quote] = max(allocation + oms.journal.realized_total(name) - cost, Decimal(0))
        missing = [
            f"{asset} (TAOS expects {qty.normalize():f}, only "
            f"{_taos_part(balances, current, asset).normalize():f} is outside the baseline)"
            for asset, qty in owned.items()
            if asset != quote and _taos_part(balances, current, asset) < qty
        ]
        if missing and accept:
            # Koin TAOS hilang di luar TAOS: menerima baseline akan membuat penutupan menjual koin
            # operator (review #62). Posisi journal harus diselesaikan dulu.
            raise ValueError(
                "refusing: the account holds less than TAOS's recorded positions for "
                + ", ".join(missing)
                + ". Resolve those positions first (they were changed outside TAOS)."
            )
        proposed = {
            asset: max(b.total - owned.get(asset, Decimal(0)), Decimal(0))
            for asset, b in balances.items()
        }
        if accept:
            oms.journal.set_external_balances(name, proposed, note="accepted by operator")
    return BaselineProposal(name, current, proposed, frozenset(owned), accept)


def _taos_part(
    balances: Mapping[str, Balance], baseline: Mapping[str, Decimal], asset: str
) -> Decimal:
    """Bagian saldo di luar baseline operator saat ini (yang mungkin milik TAOS)."""
    total = balances[asset].total if asset in balances else Decimal(0)
    return total - baseline.get(asset, Decimal(0))


def status(profile: str) -> Status:
    """Lewat daemon bila hidup (status langsung dari proses); tanpa daemon, dari DB."""
    paths = profile_paths(profile)
    try:
        return _status_from_daemon(call(socket_path(paths), "status"))
    except (DaemonUnavailableError, RemoteError, TypeError, ValueError):
        pass  # daemon error atau versi lain: status dari DB tetap tersedia (review #74, M1)
    connection = db.open_database(paths.trades_db, "trades")
    try:
        return status_from(connection, pid=running_pid(paths))
    finally:
        connection.close()


def _status_from_daemon(result: dict[str, object]) -> Status:
    known = {f.name for f in dataclasses.fields(Status)}
    return Status(**{k: v for k, v in result.items() if k in known})  # pyright: ignore[reportArgumentType]


def status_from(connection: sqlite3.Connection, *, pid: int | None) -> Status:
    state = KillSwitchStore(connection).state()
    journal = OmsJournal(connection)
    return Status(
        global_mode=state.global_mode,
        venue_modes=dict(state.venues),
        positions=position_rows(journal),
        open_orders=len(journal.active_orders()),
        running_pid=pid,
        reconciliation=journal.latest_reconciliations(),
    )


def position_rows(journal: OmsJournal) -> list[dict[str, str]]:
    return [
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
