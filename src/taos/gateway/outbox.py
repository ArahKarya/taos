"""Antrian keluar notifikasi (F4-4): `put` tidak pernah memblokir, pengiriman di thread sendiri.

Beberapa notifikasi yang menunggu digabung jadi satu pesan, supaya tetap di bawah batas laju
Telegram (sekitar satu pesan per detik per chat) saat banyak event datang bersamaan. Antrian
dibatasi; bila penuh, yang tertua dibuang dan pesan berikutnya menyebut jumlahnya.
"""

import logging
import threading
from collections import deque
from collections.abc import Callable

_log = logging.getLogger("taos.gateway")
MAX_PENDING = 200
MAX_CHARS = 3500  # di bawah batas 4096 karakter Telegram, termasuk header
MAX_ATTEMPTS = 5
MAX_BACKOFF_S = 60


class Outbox:
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        send: Callable[[int, str], None],
        recipients: tuple[int, ...],
        *,
        header: str,
        max_pending: int = MAX_PENDING,
        min_interval_s: int = 1,
        sleep: Callable[[float], object] | None = None,
    ) -> None:
        self._send = send
        self._recipients = recipients
        self._header = header
        self._max = max_pending
        self._interval = min_interval_s
        self._pending: deque[str] = deque()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self._dropped = 0
        self._attempts = 0
        self._thread: threading.Thread | None = None

    def put(self, text: str) -> None:
        with self._lock:
            self._append(text)
        self._wake.set()

    def _append(self, text: str) -> None:
        if len(self._pending) >= self._max:
            self._pending.popleft()
            self._dropped += 1
        self._pending.append(text)

    def flush_once(self) -> bool:
        """Kirim satu pesan gabungan. False bila antrian kosong atau pengiriman gagal."""
        batch, dropped = self._take()
        if not batch:
            return False
        text = self._compose(batch, dropped)
        try:
            for chat_id in self._recipients:
                self._send(chat_id, text)
        except Exception as exc:  # kegagalan kirim tidak boleh mematikan thread
            self._requeue(batch, dropped)
            self._backoff(exc)
            return False
        self._attempts = 0
        self._sleep(self._interval)
        return True

    def _take(self) -> tuple[list[str], int]:
        with self._lock:
            batch: list[str] = []
            size = 0
            while self._pending and (not batch or size + len(self._pending[0]) < MAX_CHARS):
                item = self._pending.popleft()
                batch.append(item[:MAX_CHARS])
                size += len(item) + 2
            dropped, self._dropped = self._dropped, 0
        return batch, dropped

    def _compose(self, batch: list[str], dropped: int) -> str:
        parts = [self._header]
        if dropped:
            parts.append(
                f"({dropped} older notification(s) dropped: outbox full or Telegram unreachable)"
            )
        parts.extend(batch)
        return "\n\n".join(parts)

    def _requeue(self, batch: list[str], dropped: int) -> None:
        self._attempts += 1
        with self._lock:
            if self._attempts >= MAX_ATTEMPTS:
                self._dropped += dropped + len(batch)
                self._attempts = 0
                return
            for item in reversed(batch):
                self._pending.appendleft(item)
            while len(self._pending) > self._max:
                self._pending.popleft()
                dropped += 1
            self._dropped += dropped

    def _backoff(self, exc: Exception) -> None:
        wait = min(MAX_BACKOFF_S, 2**self._attempts) if self._attempts else 0
        _log.warning("notification send failed: %s; retrying in %ss", exc, wait)
        if wait:
            self._sleep(wait)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="taos-outbox", daemon=True)
        self._thread.start()

    def stop(self, timeout_s: int = 5) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout_s)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(1)
            self._wake.clear()
            while not self._stop.is_set() and self.flush_once():
                pass
