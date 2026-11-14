"""Menjalankan aksi riset (docs/06 R7, R8, R11, R13): validasi, penjaga kueri, anggaran panggilan,
cache, lalu rantai backend berurutan dengan satu jam anggaran.

- Kode final menghentikan rantai; kode lain mencoba backend berikutnya.
- Semua backend berbagi satu tenggat; fallback tidak memperpanjang waktu.
- Tidak ada retry di level agent: amplop gagal membawa petunjuk "jangan ulangi".
"""

import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from taos.config.secrets import Secrets
from taos.obs import activity
from taos.research.channel import Action, Backend, Channel, validate_args
from taos.research.envelope import Attempt, Envelope, Item
from taos.research.errors import FINAL, ResearchError, classify
from taos.research.fetch import Fetcher
from taos.research.guard import QueryGuard
from taos.research.state import HealthState
from taos.research.urls import scrub

_log = logging.getLogger("taos.research")
GRACE_S = 1.0
# Thread backend yang lewat tenggat tidak bisa dihentikan; jumlah yang hidup dibatasi.
MAX_LIVE_WORKERS = 4
MAX_CACHE_ENTRIES = 256
URL_PARAMS = frozenset({"url", "target"})


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Deadline:
    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._end = clock() + seconds

    def remaining(self) -> float:
        return max(0.0, self._end - self._clock())


@dataclass(frozen=True)
class Call:
    """Konteks satu panggilan backend: sisa anggaran, fetcher, dan rahasia opsional."""

    deadline: Deadline
    fetcher: Fetcher
    secrets: Secrets

    def remaining(self) -> float:
        return self.deadline.remaining()


class CallBudget:
    """Anggaran panggilan riset per jendela waktu (mis. 20 per 15 menit; satu siklus keputusan)."""

    def __init__(
        self, max_calls: int, window_s: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._max = max_calls
        self._window = window_s
        self._clock = clock
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            now = self._clock()
            while self._calls and now - self._calls[0] > self._window:
                self._calls.popleft()
            if len(self._calls) >= self._max:
                return False
            self._calls.append(now)
            return True


@dataclass(frozen=True)
class ServiceDeps:
    fetcher: Fetcher
    secrets: Secrets
    state: HealthState
    guard: QueryGuard
    budget: CallBudget
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], datetime] = _utcnow


class ResearchService:
    def __init__(self, channels: tuple[Channel, ...], deps: ServiceDeps) -> None:
        self.channels = channels
        self._deps = deps
        self._cache: dict[str, tuple[float, Envelope]] = {}
        self._cache_lock = threading.Lock()
        self._workers = threading.BoundedSemaphore(MAX_LIVE_WORKERS)

    def channel(self, name: str) -> Channel:
        for channel in self.channels:
            if channel.name == name:
                return channel
        raise ResearchError("invalid_input", f"unknown research channel {name!r}")

    def route(self, url: str) -> Channel:
        """Saluran spesifik yang memiliki URL itu, atau web sebagai penangkap semua (R10)."""
        for channel in self.channels:
            if channel.name != "web" and channel.owns(url) and _has(channel, "read"):
                return channel
        return self.channel("web")

    def run(
        self,
        channel_name: str,
        action_name: str,
        raw_args: Mapping[str, object],
        *,
        backend: str | None = None,
    ) -> Envelope:
        """Monitor Live: satu panggilan = satu span (saluran.aksi, backend, jumlah item, kode
        error); argumen, URL, dan isi hasil riset tidak pernah dikirim."""
        with activity.span("research", self._span_name(channel_name, action_name)) as span:
            envelope = self._run(channel_name, action_name, raw_args, backend=backend)
            span.status = "ok" if envelope.ok else (envelope.error_code or "error")
            span.note(backend=envelope.backend, items=len(envelope.items), cached=envelope.cached)
        return envelope

    def _span_name(self, channel_name: str, action_name: str) -> str:
        """Kosakata tertutup (review M): argumen agent baru dipakai sebagai nama setelah saluran
        DAN aksinya terbukti ada; selain itu konstanta, agar tidak jadi kanal teks bebas."""
        for channel in self.channels:
            if channel.name == channel_name and _has(channel, action_name):
                return f"{channel_name}.{action_name}"
        return UNKNOWN_SPAN

    def _run(
        self,
        channel_name: str,
        action_name: str,
        raw_args: Mapping[str, object],
        *,
        backend: str | None = None,
    ) -> Envelope:
        start = self._deps.clock()
        try:
            channel = self.channel(channel_name)
            action = channel.action(action_name)
            args = validate_args(action, raw_args)
            self._deps.guard.check(args, url_params=URL_PARAMS)
            backends = _select(action, backend)
        except ResearchError as failure:
            return self._failed(channel_name, action_name, failure, (), start)
        cooldown = self._deps.state.cooldown(channel.name)
        if cooldown is not None:
            wait = self._deps.state.seconds_left(cooldown)
            failure = ResearchError(
                "rate_limited", f"{channel.name} is cooling down", retry_after_s=wait
            )
            return self._failed(channel.name, action.name, failure, (), start)
        key = _cache_key(channel.name, action.name, args, backend)
        cached = self._cached(key)
        if cached is not None:
            return cached
        if not self._deps.budget.take():
            failure = ResearchError("busy", "research call budget for this cycle is used up")
            return self._failed(channel.name, action.name, failure, (), start)
        envelope = self._chain(channel, action, args, backends, start)
        if envelope.ok:
            self._store(key, envelope, channel.cache_ttl_s)
        return envelope

    # --- rantai backend --------------------------------------------------------------------

    def _chain(
        self,
        channel: Channel,
        action: Action,
        args: Mapping[str, object],
        backends: tuple[tuple[str, Backend], ...],
        start: float,
    ) -> Envelope:
        deadline = Deadline(action.timeout_s, self._deps.clock)
        call = Call(deadline, self._deps.fetcher, self._deps.secrets)
        attempts: list[Attempt] = []
        failures: list[ResearchError] = []
        explicit = len(backends) == 1 and len(action.backends) > 1
        for label, run in backends:
            pause = None if explicit else self._deps.state.paused(channel.name, action.name, label)
            if pause is not None:
                attempts.append(Attempt(label, "skipped", f"paused after {pause.code}"))
                continue
            if deadline.remaining() <= 0:
                failures.append(ResearchError("timeout", "research time budget exhausted"))
                attempts.append(Attempt(label, "timeout", "no time left"))
                break
            try:
                items = _with_deadline(
                    run, args, call, deadline.remaining() + GRACE_S, self._workers
                )
            except Exception as exc:
                failure = classify(exc)
                failure.message = scrub(failure.message)
                wait = self._deps.state.record_failure(
                    channel.name, action.name, label, failure.code, failure.retry_after_s
                )
                attempts.append(Attempt(label, failure.code, failure.message, wait))
                failures.append(failure)
                if failure.code in FINAL:
                    break
                continue
            self._deps.state.record_success(channel.name, action.name, label)
            attempts.append(Attempt(label, "ok"))
            return Envelope(
                channel.name, action.name, True, label, tuple(items), self._deps.wall(),
                self._elapsed(start), tuple(attempts),
            )  # fmt: skip
        return self._failed(channel.name, action.name, _pick(failures), tuple(attempts), start)

    def _failed(
        self,
        channel: str,
        action: str,
        failure: ResearchError,
        attempts: tuple[Attempt, ...],
        start: float,
    ) -> Envelope:
        message = scrub(failure.message)
        if failure.retry_after_s:
            message = f"{message}; retry after {failure.retry_after_s}s"
        return Envelope(
            channel, action, False, None, (), self._deps.wall(), self._elapsed(start), attempts,
            failure.code, message, failure.hint,
        )  # fmt: skip

    def _elapsed(self, start: float) -> int:
        return int((self._deps.clock() - start) * 1000)

    # --- cache -----------------------------------------------------------------------------

    def _cached(self, key: str) -> Envelope | None:
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is None or entry[0] <= self._deps.clock():
                self._cache.pop(key, None)
                return None
            return replace(entry[1], cached=True)

    def _store(self, key: str, envelope: Envelope, ttl_s: int) -> None:
        with self._cache_lock:
            now = self._deps.clock()
            for stale in [k for k, (until, _e) in self._cache.items() if until <= now]:
                del self._cache[stale]
            while len(self._cache) >= MAX_CACHE_ENTRIES:
                del self._cache[next(iter(self._cache))]  # yang paling lama disimpan
            self._cache[key] = (now + ttl_s, envelope)


UNKNOWN_SPAN = "research.unknown"


def _has(channel: Channel, action: str) -> bool:
    return any(a.name == action for a in channel.actions)


def _select(action: Action, backend: str | None) -> tuple[tuple[str, Backend], ...]:
    if backend is None:
        return action.backends
    chosen = tuple(b for b in action.backends if b[0] == backend)
    if not chosen:
        labels = ", ".join(label for label, _ in action.backends)
        raise ResearchError("invalid_input", f"unknown backend {backend!r}; valid: {labels}")
    return chosen


def _pick(failures: list[ResearchError]) -> ResearchError:
    """Error yang dilaporkan: final bila ada, lalu error nyata, terakhir 'belum dipasang' (R7)."""
    if not failures:
        return ResearchError("upstream_error", "no backend could run")
    for failure in failures:
        if failure.code in FINAL:
            return failure
    real = [f for f in failures if f.code != "setup_required"]
    return real[0] if real else failures[0]


def _cache_key(channel: str, action: str, args: Mapping[str, object], backend: str | None) -> str:
    return json.dumps([channel, action, backend, sorted(args.items())], default=str)


def _with_deadline(
    run: Backend,
    args: Mapping[str, object],
    call: Call,
    timeout_s: float,
    workers: threading.BoundedSemaphore,
) -> list[Item]:
    """Backend di thread daemon: HTTP in-process tidak bisa diinterupsi, jadi pemanggil berhenti
    menunggu di tenggat dan melaporkan habis-waktu (R11)."""
    box: dict[str, object] = {}
    if not workers.acquire(blocking=False):
        raise ResearchError("busy", "too many research calls are still running; try later")

    def target() -> None:
        try:
            box["items"] = run(args, call)
        except BaseException as exc:
            box["error"] = exc
        finally:
            workers.release()

    worker = threading.Thread(target=target, name="taos-research", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        raise ResearchError("timeout", "the source did not answer within the time budget")
    error = box.get("error")
    if isinstance(error, BaseException):
        raise error
    items = box.get("items")
    if not isinstance(items, list):
        raise ResearchError("upstream_error", "backend returned no item list")
    return [i for i in items if isinstance(i, Item)]  # type: ignore[reportUnknownVariableType]
