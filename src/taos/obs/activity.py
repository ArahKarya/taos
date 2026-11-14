"""Cincin aktivitas daemon untuk layar Monitor Live: apa yang sedang dikerjakan sistem.

Kenapa di memori (bukan tabel): daemon berjalan di Raspberry Pi; aktivitas adalah telemetri
sesaat (detik-menit terakhir), bukan catatan audit. `deque(maxlen)` = ukuran tetap, tanpa tulis ke
kartu SD, tanpa migrasi, tanpa pembersihan. Hilang saat restart; `boot` acak per proses memberi
tahu pembaca bahwa kursornya tidak berlaku lagi. Catatan permanen tetap di journal/state.db.

Satu perekam per proses (seperti `logging`): titik instrumentasi (klien LLM, data pasar, runner
strategi, OMS, autopilot, backtest, penjadwal, riset) tidak perlu disambungkan satu per satu.

Penjaga:
- Aman-gagal: setiap metode publik menelan exception-nya sendiri (dicatat, dibatasi) dan TIDAK
  PERNAH menelan exception pemanggil; jalur trading tidak pernah gagal karena perekam ini.
- Murah: satu lock untuk append ke deque; tanpa I/O, tanpa thread.
- Tanpa teks bebas: hanya kind/status/kunci atribut dari allowlist, string berbentuk kode
  (`[A-Za-z0-9_.:/@+-]`, <= 80, tanpa deretan alfanumerik >= 24 yang mirip kunci), bilangan bulat,
  boolean, dan Decimal (sebagai string). Prompt, jawaban LLM, teks berita/riset, dan pesan error
  tidak bisa masuk: tidak ada kunci atribut untuknya, dan spasi tidak lolos.
"""

import contextlib
import itertools
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Generator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal, cast

_log = logging.getLogger("taos.activity")
RING_SIZE = 500
MAX_RUNNING = 32
MAX_LIMIT = 200
_LOG_EVERY_S = 60.0

KINDS = frozenset({
    "llm", "data", "strategy", "risk", "order", "autopilot", "backtest", "scheduler", "research",
})  # fmt: skip
ATTR_KEYS = frozenset({
    "task", "model", "prompt_tokens", "input_tokens", "output_tokens", "fallback", "symbol",
    "timeframe", "count", "side", "role", "check", "job", "mode", "cycle", "stage", "error",
    "backend", "items", "cached", "limit_s", "qty", "venue", "strategy", "slot", "code",
})  # fmt: skip
PHASES = frozenset({"start", "end", "point"})
_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+\-]{0,79}")
# Status = kata kode (ok, no_signal, FILLED, invalid_output): tanpa angka/pemisah, jadi penanda
# atau token acak tidak bisa menyamar sebagai status.
_STATUS = re.compile(r"[A-Za-z][A-Za-z_]{0,31}")
_KEYLIKE = re.compile(r"[A-Za-z0-9]{24}")  # deretan panjang tanpa pemisah: mungkin kunci/token
_DIGITS = 18  # batas panjang Decimal sebagai string: angka, bukan teks

type Value = str | int | bool
type Phase = Literal["start", "end", "point"]


def code(value: object) -> str | None:
    """String berbentuk kode, atau None (teks bebas, terlalu panjang, mirip kunci)."""
    if not isinstance(value, str) or not _CODE.fullmatch(value) or _KEYLIKE.search(value):
        return None
    return value


def status_code(value: object) -> str | None:
    return value if isinstance(value, str) and _STATUS.fullmatch(value) else None


def _value(value: object) -> Value | None:
    if isinstance(value, bool) or (isinstance(value, int) and abs(value) < 10**15):
        return value
    if isinstance(value, Decimal) and value.is_finite():
        text = format(value.normalize() if value else Decimal(0), "f")
        return text if len(text) <= _DIGITS + 2 else None
    return code(value)


def clean_attrs(attrs: Mapping[str, object]) -> dict[str, Value]:
    found = ((k, _value(v)) for k, v in attrs.items() if k in ATTR_KEYS)
    return {k: v for k, v in found if v is not None}


@dataclass(frozen=True)
class Event:
    seq: int
    span: int
    phase: Phase
    kind: str
    name: str
    at: float  # detik epoch (jam dinding)
    status: str | None = None
    duration_ms: int | None = None
    attrs: tuple[tuple[str, Value], ...] = ()

    def json(self) -> dict[str, object]:
        stamp = datetime.fromtimestamp(self.at, UTC).isoformat(timespec="milliseconds")
        return {
            "seq": self.seq, "span": self.span, "phase": self.phase, "kind": self.kind,
            "name": self.name, "at": stamp.replace("+00:00", "Z"), "status": self.status,
            "duration_ms": self.duration_ms, "attrs": dict(self.attrs),
        }  # fmt: skip


@dataclass(frozen=True)
class _Open:
    event: Event
    started: float  # monotonic


@dataclass
class Span:
    """Pegangan `Recorder.span`: status akhir + atribut tambahan (dibersihkan saat ditutup)."""

    status: str = "ok"
    attrs: dict[str, object] = field(default_factory=dict[str, object])

    def note(self, **attrs: object) -> None:
        self.attrs.update(attrs)


class Recorder:
    def __init__(self, size: int = RING_SIZE, *, max_running: int = MAX_RUNNING) -> None:
        self.boot = secrets.token_hex(4)
        self._events: deque[Event] = deque(maxlen=size)
        self._running: OrderedDict[int, _Open] = OrderedDict()
        self._max_running = max_running
        self._seq = itertools.count(1)
        self._spans = itertools.count(1)
        self._lock = threading.Lock()
        self._last_log = 0.0

    def __len__(self) -> int:
        return len(self._events)

    # --- menulis (aman-gagal) ------------------------------------------------------------

    def start(self, kind: str, name: str, **attrs: object) -> int:
        """Id span (0 = tidak tercatat; `end(0)` diabaikan)."""
        try:
            return self._start(kind, name, attrs)
        except Exception:
            self._failed()
            return 0

    def end(self, span: int, status: str = "ok", **attrs: object) -> None:
        try:
            self._end(span, status, attrs)
        except Exception:
            self._failed()

    def point(self, kind: str, name: str, status: str | None = None, **attrs: object) -> None:
        try:
            event = self._event(kind, name, "point", status, attrs)
            if event is not None:
                with self._lock:
                    self._append(event)
        except Exception:
            self._failed()

    @contextlib.contextmanager
    def span(self, kind: str, name: str, **attrs: object) -> Generator[Span]:
        """Exception pemanggil diteruskan apa adanya; yang tercatat hanya NAMA tipenya."""
        handle = Span()
        span_id = self.start(kind, name, **attrs)
        try:
            yield handle
        except BaseException as exc:
            self.end(span_id, "error", error=type(exc).__name__)
            raise
        self.end(span_id, handle.status, **handle.attrs)

    def _start(self, kind: str, name: str, attrs: Mapping[str, object]) -> int:
        span_id = next(self._spans)
        event = self._event(kind, name, "start", None, attrs, span_id)
        if event is None:
            return 0
        with self._lock:
            stored = self._append(event)
            self._running[span_id] = _Open(stored, time.monotonic())
            while len(self._running) > self._max_running:
                self._running.popitem(last=False)  # span yang tak pernah ditutup: buang tertua
        return span_id

    def _end(self, span: int, status: str, attrs: Mapping[str, object]) -> None:
        if span <= 0:
            return
        with self._lock:
            found = self._running.pop(span, None)
        if found is None:
            return
        elapsed = int((time.monotonic() - found.started) * 1000)
        opened = found.event
        event = self._event(opened.kind, opened.name, "end", status, attrs, span, elapsed)
        if event is not None:
            with self._lock:
                self._append(event)

    def _event(  # noqa: PLR0913, PLR0917 - satu baris event
        self,
        kind: str,
        name: str,
        phase: Phase,
        status: str | None,
        attrs: Mapping[str, object],
        span: int = 0,
        duration_ms: int | None = None,
    ) -> Event | None:
        clean_name = code(name)
        if kind not in KINDS or clean_name is None:
            return None
        items = tuple(clean_attrs(attrs).items())
        return Event(0, span, phase, kind, clean_name, time.time(), status_code(status),
                     duration_ms, items)  # fmt: skip

    def _append(self, event: Event) -> Event:
        stored = Event(next(self._seq), event.span, event.phase, event.kind, event.name, event.at,
                       event.status, event.duration_ms, event.attrs)  # fmt: skip
        self._events.append(stored)
        return stored

    def _failed(self) -> None:
        now = time.monotonic()
        if now - self._last_log >= _LOG_EVERY_S:
            self._last_log = now
            _log.warning("activity recorder failed; monitor data may be incomplete", exc_info=True)

    # --- membaca ---------------------------------------------------------------------------

    def snapshot(
        self, *, after: int | None, limit: int, boot: str | None = None
    ) -> dict[str, object]:
        """`after` None = `limit` event terbaru; selain itu event sesudah `after`, tertua dulu."""
        limit = max(1, min(limit, MAX_LIMIT))
        reset = after is not None and boot is not None and boot != self.boot
        with self._lock:
            events = list(self._events)
            running = [o.event for o in self._running.values()]
        oldest = events[0].seq if events else 0
        last = events[-1].seq if events else (oldest or 0)
        if after is None or reset:
            chosen, more = events[-limit:], False
        else:
            newer = [e for e in events if e.seq > after]
            chosen, more = newer[:limit], len(newer) > limit
        gap = after is not None and not reset and bool(events) and after < oldest - 1
        return {
            "boot": self.boot, "reset": reset, "gap": gap, "more": more, "last": last,
            "capacity": self._events.maxlen or 0, "events": [e.json() for e in chosen],
            "running": [e.json() for e in running],
        }  # fmt: skip


# --- validasi ulang di sisi pembaca (dashboard) ------------------------------------------


def clean_event(raw: object) -> dict[str, object] | None:
    """Event dari daemon diperlakukan sebagai data tak tepercaya: bentuk salah = dibuang."""
    if not isinstance(raw, dict):
        return None
    item = cast("dict[str, object]", raw)
    seq, span, duration = item.get("seq"), item.get("span"), item.get("duration_ms")
    if not all(_int(v) for v in (seq, span)) or not (duration is None or _int(duration)):
        return None
    name, at, attrs = code(item.get("name")), item.get("at"), item.get("attrs")
    if item.get("kind") not in KINDS or item.get("phase") not in PHASES or name is None:
        return None
    if not isinstance(at, str) or not _stamp(at) or not isinstance(attrs, dict):
        return None
    return {
        "seq": seq, "span": span, "phase": item["phase"], "kind": item["kind"], "name": name,
        "at": at, "status": status_code(item.get("status")), "duration_ms": duration,
        "attrs": clean_attrs(cast("dict[str, object]", attrs)),
    }  # fmt: skip


def _int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _stamp(value: str) -> bool:
    if len(value) > 40:
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


# --- perekam proses + tugas LLM saat ini --------------------------------------------------

_recorder = Recorder()
_task: ContextVar[str] = ContextVar("taos_activity_task", default="agent")


def recorder() -> Recorder:
    return _recorder


def install(new: Recorder) -> Recorder:
    """Ganti perekam proses (test); mengembalikan yang lama."""
    global _recorder
    old, _recorder = _recorder, new
    return old


def start(kind: str, name: str, **attrs: object) -> int:
    return _recorder.start(kind, name, **attrs)


def end(span: int, status: str = "ok", **attrs: object) -> None:
    _recorder.end(span, status, **attrs)


def point(kind: str, name: str, status: str | None = None, **attrs: object) -> None:
    _recorder.point(kind, name, status, **attrs)


def span(kind: str, name: str, **attrs: object) -> contextlib.AbstractContextManager[Span]:
    return _recorder.span(kind, name, **attrs)


def current_task() -> str:
    return _task.get()


@contextlib.contextmanager
def task(name: str) -> Generator[None]:
    """Label tugas LLM (autopilot, strategy, chat...) untuk span `llm` di klien."""
    token = _task.set(name)
    try:
        yield
    finally:
        _task.reset(token)
