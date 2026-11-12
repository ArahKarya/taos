"""Mode monitor (FR-SCH-03): skrip murah tanpa LLM, agent dibangunkan hanya di atas ambang.

Data yang diambil: harga mid dari feed lokal, posisi dari journal, dan (bila pemicunya aktif)
spread, PnL posisi, funding perps, serta saldo bebas mata uang dasar. Semua di-hash; run dengan
hash sama berhenti di "unchanged". Pemicu dievaluasi oleh `taos.scheduler.triggers`.

State per monitor di `monitor_state` (state.db): baseline harga/saldo saat terakhir bangun,
pemicu level yang sudah menyala (`fired`) dan waktu bangun terakhir (`woke_at`, untuk cooldown).
Agent sibuk atau cooldown = state tidak disentuh, sehingga pemicu dicoba lagi run berikutnya.
"""

import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, cast

from taos.config.automation_schema import MonitorConfig
from taos.config.profile import ProfilePaths
from taos.domain.types import PriceQuote
from taos.journal import db
from taos.journal.db import transaction
from taos.journal.decimal_codec import from_db
from taos.oms.periodic import utcnow
from taos.scheduler.schedule import Schedule
from taos.scheduler.service import Job
from taos.scheduler.triggers import (
    Crossing,
    Reading,
    balance_crossing,
    level_crossings,
    move_crossings,
    plain,
    pnl_pct,
    spread_pct,
)

_log = logging.getLogger("taos.scheduler")
Quote = Callable[[str], PriceQuote | None]
# (ringkasan untuk operator, prompt agent) -> (pemicu sudah ditangani?, keterangan)
Wake = Callable[[str, str], tuple[bool, str]]
Origin = Literal["schedule", "webhook"]


@dataclass(frozen=True)
class MonitorSources:
    """Sumber data opsional; None = pemicu yang membutuhkannya tidak pernah menyala."""

    funding: Callable[[str], Decimal] | None = None  # rate per jam (pecahan, bukan persen)
    balance: Callable[[], Decimal | None] | None = None  # saldo bebas mata uang dasar
    currency: str = ""


class MonitorJob:
    def __init__(  # noqa: PLR0913 - keyword-only kecuali empat dependensi inti
        self,
        paths: ProfilePaths,
        monitor: MonitorConfig,
        quote: Quote,
        wake: Wake,
        *,
        sources: MonitorSources | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._paths = paths
        self._monitor = monitor
        self._quote = quote
        self._wake = wake
        self._sources = sources or MonitorSources()
        self._clock = clock
        # Run terjadwal dan pemicu webhook tidak boleh membaca/menulis state bersamaan.
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._monitor.name

    @property
    def job(self) -> Job:
        return Job(f"monitor-{self._monitor.name}", Schedule.parse(self._monitor.every), self)

    def __call__(self, _slot: datetime) -> str:
        return self.evaluate(self._wake, origin="schedule")

    def evaluate(self, wake: Wake, *, origin: Origin) -> str:
        """Satu evaluasi; `wake` bisa berbeda (webhook memakai giliran agent terbatas)."""
        if not self._lock.acquire(blocking=False):
            return "monitor busy"
        try:
            reading, positions = self._read()
            if not reading.prices:
                return "no fresh quotes"
            return self._decide(reading, positions, wake, origin)
        finally:
            self._lock.release()

    # --- data -----------------------------------------------------------------------------

    def _read(self) -> tuple[Reading, dict[str, Decimal]]:
        quotes = {s: q for s in self._monitor.symbols if (q := self._live_quote(s)) is not None}
        prices = {s: (q.bid + q.ask) / 2 for s, q in quotes.items()}
        positions = self._positions()
        reading = Reading(
            prices=prices,
            spreads={s: spread_pct(q) for s, q in quotes.items()}
            if self._monitor.spread_pct_gte is not None
            else {},
            pnl=self._pnl(positions, prices),
            funding=self._funding(),
            balance=self._balance(),
        )
        return reading, {s: q for s, (q, _e) in positions.items()}

    def _live_quote(self, symbol: str) -> PriceQuote | None:
        quote = self._quote(symbol)
        # Harga nol/negatif tidak pernah jadi baseline.
        return quote if quote is not None and quote.bid > 0 else None

    def _positions(self) -> dict[str, tuple[Decimal, Decimal | None]]:
        """qty bersih dan harga masuk rata-rata tertimbang per simbol (posisi terbuka saja)."""
        with closing(db.connect(self._paths.trades_db)) as trades:
            rows = trades.execute("SELECT symbol, qty, avg_entry FROM positions").fetchall()
        qty: dict[str, Decimal] = {}
        cost: dict[str, Decimal | None] = {}
        for symbol, raw_qty, raw_entry in rows:
            key, amount = str(symbol), from_db(raw_qty)
            qty[key] = qty.get(key, Decimal(0)) + amount
            entry = from_db(raw_entry) if raw_entry is not None else None
            known = cost.get(key, Decimal(0))
            cost[key] = None if entry is None or known is None else known + amount * entry
        return {
            s: (q, _average(cost.get(s), q)) for s, q in sorted(qty.items()) if q != 0
        }  # fmt: skip

    def _pnl(
        self, positions: dict[str, tuple[Decimal, Decimal | None]], prices: dict[str, Decimal]
    ) -> dict[str, Decimal]:
        monitor = self._monitor
        if monitor.position_pnl_pct_lte is None and monitor.position_pnl_pct_gte is None:
            return {}
        pnl: dict[str, Decimal] = {}
        for symbol, (qty, entry) in positions.items():
            mid = prices.get(symbol)
            if mid is not None and entry is not None and entry > 0:
                pnl[symbol] = pnl_pct(qty, entry, mid)
        return pnl

    def _funding(self) -> dict[str, Decimal]:
        source = self._sources.funding
        if self._monitor.funding_abs_gte is None or source is None:
            return {}
        rates: dict[str, Decimal] = {}
        for symbol in self._monitor.symbols:
            try:
                rates[symbol] = source(symbol) * 100
            except Exception as exc:  # sumber data gagal = pemicu diam, bukan job error
                _log.warning("monitor %s: funding for %s unavailable: %s",
                             self._monitor.name, symbol, type(exc).__name__)  # fmt: skip
        return rates

    def _balance(self) -> Decimal | None:
        source = self._sources.balance
        if self._monitor.balance_drop_pct is None or source is None:
            return None
        try:
            return source()
        except Exception as exc:
            _log.warning("monitor %s: balance unavailable: %s",
                         self._monitor.name, type(exc).__name__)  # fmt: skip
            return None

    # --- keputusan ------------------------------------------------------------------------

    def _decide(
        self, reading: Reading, positions: dict[str, Decimal], wake: Wake, origin: Origin
    ) -> str:
        with closing(db.open_database(self._paths.state_db, "state")) as state:
            previous = _load_state(state, self._monitor.name)
        baseline = previous[1] if previous is not None else None
        data = _data(self._monitor, reading, positions, baseline)
        digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        if previous is not None and previous[0] == digest:
            return "unchanged"
        fired = set(_strings(baseline, "fired"))
        levels = {c.key: c for c in level_crossings(self._monitor, reading)}
        crossings = [*self._relative(baseline, reading), *(
            c for k, c in levels.items() if k not in fired
        )]  # fmt: skip
        # Webhook hanya melapor: state bersama (baseline, `fired`, cooldown) milik run terjadwal,
        # yang membangunkan agent penuh; webhook tidak boleh mendahuluinya (review M3).
        persist = origin == "schedule"
        if not crossings:
            if not persist:
                return "below threshold"
            # Level yang kembali aman dipersenjatai lagi (dikeluarkan dari `fired`).
            kept = {**_fill(baseline, data), "fired": sorted(fired & levels.keys())}
            self._save(digest, kept)
            return "baseline recorded" if baseline is None else "changed below threshold"
        cooling = self._cooling(baseline)
        if cooling:
            return f"cooldown: {len(crossings)} trigger(s) wait {cooling}"
        consumed, detail = wake(*self._texts(crossings, positions, origin))
        if consumed and persist:
            woke = {**data, "fired": sorted(levels), "woke_at": self._clock().isoformat()}
            self._save(digest, woke)
        return f"threshold crossed: {detail}"

    def _relative(self, baseline: dict[str, object] | None, reading: Reading) -> list[Crossing]:
        if baseline is None:
            return []
        before = {k: Decimal(v) for k, v in _string_map(baseline, "prices").items()}
        moves = move_crossings(self._monitor, before, reading.prices)
        balance = _decimal(baseline.get("balance"))
        currency = self._sources.currency or "base"
        return [*moves, *balance_crossing(self._monitor, balance, reading.balance, currency)]

    def _cooling(self, baseline: dict[str, object] | None) -> str:
        cooldown = self._monitor.cooldown
        woke = baseline.get("woke_at") if baseline is not None else None
        if cooldown is None or not isinstance(woke, str):
            return ""
        until = Schedule.parse(cooldown).next_after(datetime.fromisoformat(woke))
        now = self._clock()
        return f"until {until.isoformat()}" if until is not None and now < until else ""

    def _save(self, digest: str, baseline: dict[str, object]) -> None:
        with closing(db.open_database(self._paths.state_db, "state")) as state:
            _save_state(state, self._monitor.name, digest, baseline)

    def _texts(
        self, crossings: list[Crossing], positions: dict[str, Decimal], origin: Origin
    ) -> tuple[str, str]:
        name = self._monitor.name
        held = ", ".join(f"{s} {plain(q)}" for s, q in positions.items()) or "none"
        source = (
            f"monitor '{name}' (evaluated early on an authenticated webhook request; report only)"
            if origin == "webhook"
            else f"monitor '{name}'"
        )
        summary = f"🔔 Monitor {name}: " + "; ".join(c.text for c in crossings)
        prompt = "\n".join([
            f"[Automatic wake-up by {source}, not typed by the operator]",
            "These deterministic triggers crossed their thresholds since the last wake-up:",
            *(f"- {c.text}" for c in crossings),
            f"Open positions: {held}",
            "Reassess the open positions and plans with your tools. Reply briefly. Propose an"
            " order only if it is clearly needed; every order still goes through the Risk Engine.",
        ])  # fmt: skip
        return summary, prompt


def _average(cost: Decimal | None, qty: Decimal) -> Decimal | None:
    return None if cost is None else cost / qty


def _data(
    monitor: MonitorConfig,
    reading: Reading,
    positions: dict[str, Decimal],
    baseline: dict[str, object] | None,
) -> dict[str, object]:
    """Data yang di-hash. Hanya bagian dari pemicu aktif: monitor harga-saja tetap sama dengan
    sebelum pemicu baru ada."""
    # Simbol tanpa quote sesaat tetap memakai harga baseline lamanya (review #84, M2).
    prices = {**_string_map(baseline, "prices"), **{s: plain(p) for s, p in reading.prices.items()}}
    data: dict[str, object] = {
        "prices": prices,
        "positions": {s: plain(q) for s, q in positions.items()},
    }
    extras = {
        "spreads": {s: plain(v) for s, v in reading.spreads.items()},
        "pnl": {s: plain(v) for s, v in reading.pnl.items()},
        "funding": {s: plain(v) for s, v in reading.funding.items()},
    }
    data.update({k: v for k, v in extras.items() if v})
    if monitor.balance_drop_pct is not None and reading.balance is not None:
        data["balance"] = plain(reading.balance)
    return data


def _fill(baseline: dict[str, object] | None, data: dict[str, object]) -> dict[str, object]:
    """Baseline lama dipertahankan; yang belum pernah tercatat (simbol/saldo baru) diisi."""
    if baseline is None:
        return dict(data)
    prices = {**_string_map(data, "prices"), **_string_map(baseline, "prices")}
    filled = {**data, **baseline, "prices": prices}
    if "balance" not in baseline and "balance" in data:
        filled["balance"] = data["balance"]
    return filled


def _string_map(source: dict[str, object] | None, key: str) -> dict[str, str]:
    raw = source.get(key) if source is not None else None
    items = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
    return {k: v for k, v in items.items() if isinstance(v, str)}


def _strings(source: dict[str, object] | None, key: str) -> list[str]:
    raw = source.get(key) if source is not None else None
    items = cast("list[object]", raw) if isinstance(raw, list) else []
    return [v for v in items if isinstance(v, str)]


def _decimal(value: object) -> Decimal | None:
    if not isinstance(value, str):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _load_state(conn: sqlite3.Connection, name: str) -> tuple[str, dict[str, object]] | None:
    row = conn.execute(
        "SELECT data_hash, baseline_json FROM monitor_state WHERE name = ?", (name,)
    ).fetchone()
    if row is None:
        return None
    baseline: object = json.loads(str(row[1]))
    return str(row[0]), baseline if isinstance(baseline, dict) else {}  # type: ignore[return-value]


def _save_state(
    conn: sqlite3.Connection, name: str, digest: str, baseline: dict[str, object]
) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO monitor_state (name, data_hash, baseline_json, updated_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET data_hash = excluded.data_hash,"
            " baseline_json = excluded.baseline_json, updated_at = excluded.updated_at",
            (name, digest, json.dumps(baseline, sort_keys=True), utcnow().isoformat()),
        )
