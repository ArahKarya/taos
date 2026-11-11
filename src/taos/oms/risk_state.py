"""NFR-02: cooldown transient dan pemutus sirkuit OMS bertahan melewati restart.

Tanpa ini, restart (crash, watchdog, reboot Pi) menghapus cooldown 60 s dan hitungan pemutus
sirkuit, sehingga agent yang sedang menabrak batas bisa langsung mencoba lagi dari nol.

- Memori proses tetap sumber kebenaran selama proses hidup; tabel `risk_state` hanya salinannya.
  Tulis gagal = dicatat di log, tidak pernah membuat submit/exit gagal.
- Saat start, state dipulihkan dengan jam dinding: cooldown yang sudah lewat dibuang, dan sisa
  cooldown tidak pernah lebih dari `transient_cooldown_s` (jam Pi tanpa RTC bisa mundur).
  Penolakan policy di luar jendela dibuang; yang "di masa depan" dijepit ke sekarang.
- State yang tidak terbaca = fail-closed untuk order PEMBUKA saja: kill switch (mode kill)
  diaktifkan, yang tetap mengizinkan order pengurang risiko (R1) dan mempertahankan stop. Isi
  yang rusak sekaligus direparasi (lihat `restore_guards`) agar tidak mengunci di setiap restart.
"""

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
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
READ_ATTEMPTS = 3
READ_RETRY_S = 0.2
_SHOWN = 200  # isi baris rusak yang dicatat di log (hanya timestamp/angka, tanpa rahasia)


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


def restore_guards(  # noqa: PLR0913 - dependensi OMS, injeksi test
    connection: sqlite3.Connection,
    venue: str,
    config: RiskConfig,
    killswitch: KillSwitchStore,
    *,
    clock: Callable[[], datetime],
    actor: str,
    sleep: Callable[[float], None] = time.sleep,
) -> RiskGuards:
    """State tersimpan untuk venue ini (review B15, M1).

    - Gagal BACA (DB terkunci, tabel hilang): dicoba ulang sebentar; tetap gagal -> kill switch
      sekali, tanpa menghapus apa pun (isinya mungkin baik).
    - Isi RUSAK: kill switch sekali, dan hanya kunci yang rusak dihapus (dicatat isinya), sehingga
      setelah operator resume, restart berikutnya tidak mengunci lagi. Kunci yang terbaca dipakai.
    """
    rows = _read(connection, venue, sleep)
    if rows is None:
        _log.error("risk state for %s could not be read; kill switch on, nothing deleted", venue)
        _kill(killswitch, actor)
        return RiskGuards(connection, venue, clock=clock)
    cap = timedelta(seconds=config.transient_cooldown_s)
    restored, broken = _parse(rows, clock(), cap)
    if broken:
        _repair(connection, venue, broken)
        _kill(killswitch, actor)
    return RiskGuards(
        connection,
        venue,
        clock=clock,
        cooldown_until=restored.cooldown_until,
        policy=PolicyRejectionBreaker(events=restored.policy_events),
        venue_errors=VenueErrorBreaker(streaks={venue: restored.venue_streak}),
    )


@dataclass(frozen=True)
class _Restored:
    cooldown_until: datetime | None = None
    policy_events: tuple[datetime, ...] = ()
    venue_streak: int = 0


def _read(
    connection: sqlite3.Connection, venue: str, sleep: Callable[[float], None]
) -> list[tuple[str, str]] | None:
    for attempt in range(READ_ATTEMPTS):
        try:
            rows = connection.execute(
                "SELECT key, value_json FROM risk_state WHERE scope = ?", (venue,)
            ).fetchall()
        except sqlite3.Error as exc:
            _log.warning("reading risk state failed (%s), attempt %d", exc, attempt + 1)
            if attempt + 1 < READ_ATTEMPTS:
                sleep(READ_RETRY_S)
            continue
        return [(str(key), str(value)) for key, value in rows]
    return None


def _parse(
    rows: list[tuple[str, str]], now: datetime, cap: timedelta
) -> tuple[_Restored, list[tuple[str, str]]]:
    restored, broken = _Restored(), list[tuple[str, str]]()
    for key, text in rows:
        try:
            if key == COOLDOWN_KEY:
                restored = replace(restored, cooldown_until=_cooldown(text, now, cap))
            elif key == POLICY_KEY:
                restored = replace(restored, policy_events=_policy_events(text, now))
            elif key == VENUE_KEY:
                restored = replace(restored, venue_streak=_streak(text))
            else:
                raise ValueError(f"unknown key {key}")
        except Exception:
            broken.append((key, text))
    return restored, broken


def _repair(connection: sqlite3.Connection, venue: str, broken: list[tuple[str, str]]) -> None:
    try:
        with _transaction(connection):
            for key, _text in broken:
                connection.execute(
                    "DELETE FROM risk_state WHERE scope = ? AND key = ?", (venue, key)
                )
    except Exception:
        _log.exception("repairing risk state failed; keys %s", [key for key, _ in broken])
        return
    for key, text in broken:
        _log.error("dropped unreadable risk state %s for %s: %r", key, venue, text[:_SHOWN])


def _kill(killswitch: KillSwitchStore, actor: str) -> None:
    try:
        if killswitch.state().global_mode is None:
            killswitch.activate(mode="kill", trigger=UNREADABLE_TRIGGER, actor=actor)
    except Exception:
        _log.exception("activating the kill switch for unreadable risk state failed")


def _cooldown(text: str, now: datetime, cap: timedelta) -> datetime | None:
    until = _aware(str(_object(text)["until"]))
    if until <= now:
        return None  # sudah lewat selama proses mati
    return min(until, now + cap)


def _policy_events(text: str, now: datetime) -> tuple[datetime, ...]:
    raw = _object(text)["events"]
    if not isinstance(raw, list):
        raise TypeError("policy_rejections.events must be a list")
    events = [min(_aware(str(item)), now) for item in cast("list[object]", raw)]
    return tuple(e for e in events if now - e <= POLICY_WINDOW)


def _streak(text: str) -> int:
    streak = _object(text).get("streak", 0)
    if not isinstance(streak, int) or isinstance(streak, bool) or streak < 0:
        raise ValueError("venue_errors.streak must be an integer >= 0")
    return streak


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
