"""Dead-man heartbeat ke monitor eksternal (FR-SCH-06): ping hanya selama TAOS benar-benar menjaga.

Stop guardian mati bersama daemon, jadi monitor di luar Pi harus tahu kapan TAOS berhenti
menjaga posisi. Ping dikirim tiap `heartbeat.interval_s` **hanya bila** feed harga tidak basi,
thread stop guardian baru saja menyelesaikan tick, dan rekonsiliasi tidak gagal/selisih/macet.
Bila tidak sehat, ping berhenti (monitor membunyikan alarm) dan alasannya dicatat sekali per
episode. Ini berbeda dari `deadman.py` (jadwal `scheduleCancel` Hyperliquid di venue).

URL ping biasanya memuat token: diperlakukan sebagai rahasia (didaftarkan ke redaksi log); log
hanya menyebut host. Thread ini tidak memegang `oms.lock` dan tidak pernah melempar, jadi ping
yang lambat atau gagal tidak bisa menghambat trading.
"""

import logging
import re
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import SecretsError, load_secrets
from taos.journal import db
from taos.obs.logging import register_secret
from taos.oms.periodic import Periodic, utcnow
from taos.oms.reconcile import RECONCILE_MAX_AGE_S
from taos.runtime import TradingRuntime

_log = logging.getLogger("taos.heartbeat")
ENV_NAME = "HEARTBEAT_URL"
_HTTPS = re.compile(r"^https://\S+$")
# Guardian memeriksa tiap 1 detik; 15 detik tanpa tick selesai = macet atau mati.
GUARDIAN_MAX_AGE = timedelta(seconds=15)
RECONCILE_MAX_AGE = timedelta(seconds=RECONCILE_MAX_AGE_S)
_FAILING = frozenset({"error", "mismatch"})


@dataclass(frozen=True)
class HealthSignals:
    """Pembaca kesehatan loop trading; masing-masing aman dipanggil dari thread lain."""

    stale_symbols: Callable[[], tuple[str, ...]]
    guardian_tick: Callable[[], datetime | None]
    reconciliation: Callable[[], tuple[str, datetime] | None]


def health_problems(signals: HealthSignals, *, now: datetime, started: datetime) -> list[str]:
    """Alasan tidak sehat (kosong = sehat). Sinyal yang belum ada diberi tenggat sejak start."""
    problems: list[str] = []
    stale = signals.stale_symbols()
    if stale:
        problems.append(f"price feed stale: {', '.join(stale)}")
    tick = signals.guardian_tick()
    if (tick or started) < now - GUARDIAN_MAX_AGE:
        last = "never" if tick is None else f"{int((now - tick).total_seconds())} s ago"
        problems.append(f"stop guardian not ticking (last tick: {last})")
    recon = signals.reconciliation()
    if recon is not None and recon[0] in _FAILING:
        problems.append(f"reconciliation {recon[0]}")
    elif (recon[1] if recon else started) < now - RECONCILE_MAX_AGE:
        problems.append(f"no reconciliation result for over {RECONCILE_MAX_AGE_S} s")
    return problems


def host_of(url: str) -> str:
    try:
        return httpx.URL(url).host or "?"
    except httpx.InvalidURL:
        return "?"


class Heartbeat(Periodic):
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        url: str,
        signals: HealthSignals,
        *,
        interval_s: int,
        timeout_s: int,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        super().__init__("taos-heartbeat", interval_s=interval_s, clock=clock)
        self._url = url
        self.host = host_of(url)
        self._signals = signals
        self._timeout = timeout_s
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_s, follow_redirects=False)
        self._started = clock()
        self._unhealthy = False
        self._ping_failing = False

    def close(self) -> None:
        self.stop()
        if self._owns_client and not self.alive():
            self._client.close()

    def tick(self) -> bool | None:
        """True bila ping diterima; False bila tidak sehat atau ping gagal; None bila belum
        waktunya. Tidak pernah melempar."""
        if not self._due():
            return None
        if not self._healthy():
            return False
        return self._ping()

    def _healthy(self) -> bool:
        try:
            problems = health_problems(self._signals, now=self._clock(), started=self._started)
        except Exception as exc:  # sinyal rusak = tidak bisa membuktikan sehat
            problems = [f"health check failed: {type(exc).__name__}"]
        if problems and not self._unhealthy:
            _log.warning(
                "dead-man heartbeat to %s paused, the external monitor will alert: %s",
                self.host, "; ".join(problems),
            )  # fmt: skip
        elif not problems and self._unhealthy:
            _log.info("trading loops healthy again; dead-man heartbeat to %s resumes", self.host)
        self._unhealthy = bool(problems)
        return not problems

    def _ping(self) -> bool:
        try:
            response = self._client.get(self._url, timeout=self._timeout)
            failure = None if response.status_code < 400 else f"HTTP {response.status_code}"
        except Exception as exc:  # httpx.HTTPError dan lainnya: pesan bisa memuat URL
            failure = type(exc).__name__
        if failure is not None:
            if not self._ping_failing:
                _log.warning("dead-man heartbeat ping to %s failed (%s)", self.host, failure)
            self._ping_failing = True
            return False
        if self._ping_failing:
            _log.info("dead-man heartbeat ping to %s recovered", self.host)
        self._ping_failing = False
        return True


def resolve_url(config: TaosConfig, env_path: Path) -> str | None:
    """`HEARTBEAT_URL` di `.env` profil menang atas `heartbeat.url` di config."""
    try:
        secrets = load_secrets(env_path)
    except SecretsError:
        secrets = None
    if secrets is not None and secrets.has(ENV_NAME):
        url = secrets.get(ENV_NAME).strip()
        if not _HTTPS.fullmatch(url):
            raise ValueError(f"{ENV_NAME} in .env must be an https URL")
        return url
    return config.heartbeat.url


def latest_reconciliation(trades_db: Path, venue: str) -> tuple[str, datetime] | None:
    """Koneksi sesaat milik thread heartbeat (tidak berbagi koneksi OMS)."""
    with closing(db.connect(trades_db)) as conn:
        row: tuple[str, str] | None = conn.execute(
            "SELECT status, at FROM reconciliations WHERE venue = ? ORDER BY at DESC, rowid DESC"
            " LIMIT 1",
            (venue,),
        ).fetchone()
    return None if row is None else (str(row[0]), datetime.fromisoformat(str(row[1])))


def serve_heartbeat(  # noqa: PLR0913 - titik perakitan proses
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    *,
    write: Callable[[str], None],
    client: httpx.Client | None = None,
) -> Heartbeat | None:
    try:
        url = resolve_url(config, paths.env)
    except ValueError as exc:
        write(f"Dead-man heartbeat off: {exc}")
        return None
    if url is None:
        if config.mode != "paper":
            write(f"Dead-man heartbeat off: set {ENV_NAME} in {paths.env} (see runbook)")
        return None
    register_secret(url)
    venue = runtime.venue.name
    signals = HealthSignals(
        stale_symbols=runtime.feed.stale_symbols,
        guardian_tick=runtime.guardian.last_tick,
        reconciliation=lambda: _safe_reconciliation(paths.trades_db, venue),
    )
    beat = Heartbeat(url, signals, interval_s=config.heartbeat.interval_s,
                     timeout_s=config.heartbeat.timeout_s, client=client)  # fmt: skip
    beat.start()
    stack.callback(beat.close)
    write(
        f"Dead-man heartbeat on: {beat.host} every {config.heartbeat.interval_s} s"
        " (paused while feeds, stop guardian or reconciliation are unhealthy)"
    )
    return beat


def _safe_reconciliation(trades_db: Path, venue: str) -> tuple[str, datetime] | None:
    try:
        return latest_reconciliation(trades_db, venue)
    except sqlite3.Error as exc:
        # Journal tak terbaca = tidak bisa membuktikan sehat: dilaporkan sebagai error.
        _log.debug("reconciliation read failed: %s", type(exc).__name__)
        return ("error", utcnow())
