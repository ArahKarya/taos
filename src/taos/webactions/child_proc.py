"""Pengawasan proses anak backtest (review U3 L6).

- stdout/stderr dibaca bertahap oleh thread pembaca dengan batas byte: kelebihan dibuang (tetap
  dikuras agar anak tidak macet menulis), tidak pernah ditampung utuh di memori daemon.
- Status anak hanya diperiksa (`poll`, yang juga me-reap) DI BAWAH lock yang sama dengan
  pengiriman sinyal: `killpg` hanya dikirim selagi anak belum di-reap, jadi tidak pernah ke grup
  proses yang pid-nya sudah dipakai ulang.
- Berhenti (batal, tenggat wall-clock, shutdown): SIGTERM ke grup proses, SIGKILL setelah
  tenggat, lalu anak selalu di-reap dan pipa ditutup.
"""

import contextlib
import os
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import IO, Protocol

CHUNK = 64 * 1024
POLL_S = 0.1
JOIN_S = 5.0


class Child(Protocol):
    pid: int
    returncode: int | None
    stdout: IO[bytes] | None
    stderr: IO[bytes] | None

    def poll(self) -> int | None: ...


@dataclass
class _Capture:
    limit: int
    data: bytearray = field(default_factory=bytearray)
    overflow: bool = False

    def drain(self, stream: IO[bytes] | None) -> None:
        if stream is None:
            return
        read = getattr(stream, "read1", stream.read)
        with contextlib.suppress(OSError, ValueError):
            while chunk := read(CHUNK):
                room = self.limit - len(self.data)
                if len(chunk) > room:
                    self.overflow = True
                self.data += chunk[: max(room, 0)]


@dataclass(frozen=True)
class Supervised:
    code: int | None
    out: bytes
    err: bytes
    out_overflow: bool
    timed_out: bool
    stopped: bool


@dataclass(frozen=True)
class Limits:
    wall_s: float
    out_bytes: int
    err_bytes: int
    grace_s: float


def supervise(  # noqa: PLR0913 - anak, lock bersama, dan jam yang bisa diganti test
    child: Child,
    lock: threading.Lock,
    should_stop: Callable[[], bool],
    limits: Limits,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Supervised:
    out, err = _Capture(limits.out_bytes), _Capture(limits.err_bytes)
    readers = [threading.Thread(target=c.drain, args=(s,), daemon=True)
               for c, s in ((out, child.stdout), (err, child.stderr))]  # fmt: skip
    for reader in readers:
        reader.start()
    deadline, timed_out, term_at = clock() + limits.wall_s, False, None
    while True:
        with lock:
            code = child.poll()
            if code is not None:
                break
            now = clock()
            timed_out = timed_out or now >= deadline
            if term_at is None and (timed_out or should_stop()):
                term_at = now
                _signal(child, signal.SIGTERM)
            elif term_at is not None and now - term_at >= limits.grace_s:
                _signal(child, signal.SIGKILL)
        sleep(POLL_S)
    for reader in readers:
        reader.join(JOIN_S)
    _close(child)
    return Supervised(code, bytes(out.data), bytes(err.data), out.overflow, timed_out,
                      term_at is not None)  # fmt: skip


def _signal(child: Child, sig: signal.Signals) -> None:
    """Hanya dipanggil di bawah lock pengawas dengan `poll()` = None (anak belum di-reap)."""
    if child.pid <= 1:  # pid 0/1 = grup proses sendiri / init: jangan pernah dikirimi sinyal
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, sig)


def _close(child: Child) -> None:
    for stream in (child.stdout, child.stderr):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()
