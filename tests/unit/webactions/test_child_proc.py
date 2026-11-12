"""U3 review L6: pengawas anak backtest dengan proses sungguhan — batas baca, reap, sinyal aman."""

import signal
import subprocess
import sys
import threading
import time

import pytest

from taos.webactions import child_proc
from taos.webactions.child_proc import Limits, supervise

LIMITS = Limits(wall_s=30, out_bytes=1024, err_bytes=256, grace_s=0.5)


def _spawn(code: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603 - interpreter test, kode tetap
        [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )  # fmt: skip


def test_large_output_is_capped_but_drained_so_the_child_finishes() -> None:
    child = _spawn("import sys; sys.stdout.write('x' * 5_000_000); sys.stderr.write('e' * 9000)")

    done = supervise(child, threading.Lock(), lambda: False, LIMITS)

    assert done.code == 0  # tidak macet pada pipa penuh
    assert len(done.out) == LIMITS.out_bytes
    assert done.out_overflow is True
    assert len(done.err) == LIMITS.err_bytes
    assert child.stdout is not None
    assert child.stdout.closed


def test_wall_clock_timeout_escalates_to_sigkill_and_reaps() -> None:
    child = _spawn(
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready',"
        " flush=True); time.sleep(60)"
    )
    started = time.monotonic()

    done = supervise(child, threading.Lock(), lambda: False,
                     Limits(wall_s=0.5, out_bytes=1024, err_bytes=256, grace_s=0.5))  # fmt: skip

    assert done.timed_out is True
    assert done.code == -signal.SIGKILL  # SIGTERM diabaikan -> SIGKILL
    assert child.returncode is not None  # sudah di-reap
    assert time.monotonic() - started < 10


def test_cancel_sends_sigterm_to_the_group() -> None:
    child = _spawn("import time; time.sleep(60)")
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()

    done = supervise(child, threading.Lock(), stop.is_set, LIMITS)

    assert done.stopped is True
    assert done.code == -signal.SIGTERM


def test_no_signal_once_the_child_has_exited(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[int] = []
    monkeypatch.setattr(child_proc.os, "killpg", lambda pid, sig: sent.append(sig))
    child = _spawn("pass")
    assert child.stdout is not None
    assert child.stdout.read() == b""  # EOF: anak sudah keluar, tetapi belum di-reap
    time.sleep(0.1)

    done = supervise(child, threading.Lock(), lambda: True, LIMITS)  # minta berhenti sejak awal

    assert done.code == 0
    assert sent == []  # poll di bawah lock dulu: tidak ada sinyal ke pid yang sudah selesai
