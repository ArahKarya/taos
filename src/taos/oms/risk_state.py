"""NFR-02: cooldown transient dan pemutus sirkuit OMS bertahan melewati restart.

Tanpa ini, restart (crash, watchdog, reboot Pi) menghapus cooldown 60 s dan hitungan pemutus
sirkuit, sehingga agent yang sedang menabrak batas bisa langsung mencoba lagi dari nol.

- Memori proses tetap sumber kebenaran selama proses hidup; tabel `risk_state` hanya salinannya.
  Tulis gagal = dicatat di log, tidak pernah membuat submit/exit gagal.
- Saat start, state dipulihkan dengan jam dinding: cooldown yang sudah lewat dibuang, dan sisa
  cooldown tidak pernah lebih dari `transient_cooldown_s` (jam Pi tanpa RTC bisa mundur).
  Penolakan policy di luar jendela dibuang; yang "di masa depan" dijepit ke sekarang.
- State yang tidak terbaca = fail-closed untuk order PEMBUKA saja: kill switch (mode kill)
  diaktifkan, yang tetap mengizinkan order pengurang risiko (R1) dan mempertahankan stop.
"""

import json
import logging
import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import cast

from taos.config.schema import RiskConfig
from taos.risk.breakers import POLICY_WINDOW, PolicyRejectionBreaker, VenueErrorBreaker
from taos.risk.killswitch import KillSwitchStore

_log = logging.getLogger("taos.oms")
COOLDOWN_KEY = "cooldown_until"
POLICY_KEY = "policy_rejections"
VENUE_KEY = "venue_errors"
UNREADABLE_TRIGGER = "risk_state:unreadable"


class RiskGuards:
    """Cooldown + pemutus sirkuit satu OMS (satu venue), dengan salinan di trades.db."""

    def __init__(  # noqa: PLR0913 - state yang dipulihkan, keyword-only
        self,
        connection: sqlite3.Connection,
        venue: str,
        *,
        clock: Callable[[], datetime],
        cooldown_until: datetime | None = None,
        policy: PolicyRejectionBreaker | None = None,
        venue_errors: VenueErrorBreaker | None = None,
    ) -> None:
        self._conn = connection
        self._venue = venue
        self._clock = clock
        self._cooldown_until = cooldown_until
        self._policy = policy or PolicyRejectionBreaker()
        self._venue_errors = venue_errors or VenueErrorBreaker()

    @property
    def cooldown_until(self) -> datetime | None:
        return self._cooldown_until

    def start_cooldown(self, until: datetime) -> None:
        self._cooldown_until = until
        self._save(COOLDOWN_KEY, {"until": until.isoformat()})

    def policy_rejected(self, at: datetime) -> bool:
        """True bila ambang pemutus sirkuit policy tercapai."""
        tripped = self._policy.record(at)
        self._save(POLICY_KEY, {"events": [e.isoformat() for e in self._policy.events()]})
        return tripped

    def venue_error(self) -> bool:
        """True bila ambang error beruntun venue tercapai."""
        tripped = self._venue_errors.record_error(self._venue)
        self._save(VENUE_KEY, {"streak": self._venue_errors.streak(self._venue)})
        return tripped

    def venue_ok(self) -> None:
        if self._venue_errors.streak(self._venue) == 0:
            return  # tidak ada yang berubah: jangan menulis DB di setiap order sukses
        self._venue_errors.record_success(self._venue)
        self._save(VENUE_KEY, {"streak": 0})

    def _save(self, key: str, value: dict[str, object]) -> None:
        try:
            with _transaction(self._conn):
                self._conn.execute(
                    "INSERT INTO risk_state (scope, key, value_json, updated_at)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT (scope, key) DO UPDATE SET"
                    " value_json = excluded.value_json, updated_at = excluded.updated_at",
                    (self._venue, key, json.dumps(value), self._clock().isoformat()),
                )
        except Exception:
            # State di memori tetap berlaku untuk proses ini; hanya restart yang kehilangannya.
            # Tidak pernah raise: dipanggil setelah order terkirim dan di jalur exit.
            _log.exception("persisting risk state %s failed", key)


def restore_guards(  # noqa: PLR0913 - dependensi OMS
    connection: sqlite3.Connection,
    venue: str,
    config: RiskConfig,
    killswitch: KillSwitchStore,
    *,
    clock: Callable[[], datetime],
    actor: str,
) -> RiskGuards:
    """State tersimpan untuk venue ini; tidak terbaca -> kill switch (order pembuka saja)."""
    try:
        cap = timedelta(seconds=config.transient_cooldown_s)
        return _load(connection, venue, clock=clock, cooldown_cap=cap)
    except Exception:
        _log.exception("risk state for %s is unreadable; kill switch on", venue)
    try:
        if killswitch.state().global_mode is None:
            killswitch.activate(mode="kill", trigger=UNREADABLE_TRIGGER, actor=actor)
    except Exception:
        _log.exception("activating the kill switch for unreadable risk state failed")
    return RiskGuards(connection, venue, clock=clock)


def _load(
    connection: sqlite3.Connection,
    venue: str,
    *,
    clock: Callable[[], datetime],
    cooldown_cap: timedelta,
) -> RiskGuards:
    rows = connection.execute(
        "SELECT key, value_json FROM risk_state WHERE scope = ?", (venue,)
    ).fetchall()
    stored = {str(key): _object(value) for key, value in rows}
    now = clock()
    events = _policy_events(stored.get(POLICY_KEY), now, POLICY_WINDOW)
    streak = int(str(stored.get(VENUE_KEY, {}).get("streak", 0)))
    if streak < 0:
        raise ValueError("venue_errors.streak must be >= 0")
    return RiskGuards(
        connection,
        venue,
        clock=clock,
        cooldown_until=_cooldown(stored.get(COOLDOWN_KEY), now, cooldown_cap),
        policy=PolicyRejectionBreaker(events=events),
        venue_errors=VenueErrorBreaker(streaks={venue: streak}),
    )


def _cooldown(value: dict[str, object] | None, now: datetime, cap: timedelta) -> datetime | None:
    if value is None:
        return None
    until = _aware(str(value["until"]))
    if until <= now:
        return None  # sudah lewat selama proses mati
    return min(until, now + cap)


def _policy_events(
    value: dict[str, object] | None, now: datetime, window: timedelta
) -> list[datetime]:
    if value is None:
        return []
    raw = value["events"]
    if not isinstance(raw, list):
        raise TypeError("policy_rejections.events must be a list")
    events = [min(_aware(str(item)), now) for item in cast("list[object]", raw)]
    return [e for e in events if now - e <= window]


def _object(text: str) -> dict[str, object]:
    value: object = json.loads(text)
    if not isinstance(value, dict):
        raise TypeError("risk state value must be a JSON object")
    return cast("dict[str, object]", value)


def _aware(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("risk state timestamps must be timezone-aware")
    return moment


@contextmanager
def _transaction(connection: sqlite3.Connection) -> Generator[None]:
    """BEGIN IMMEDIATE ... COMMIT; ikut transaksi pemanggil bila sudah ada."""
    if connection.in_transaction:
        yield
        return
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")
