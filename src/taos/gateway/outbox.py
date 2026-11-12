"""Antrian keluar notifikasi (F4-4) di state.db, dikirim oleh thread sendiri.

Notifier menulis antrian dalam transaksi yang sama dengan kursor journal, lalu outbox menghapus
baris hanya setelah Telegram menerimanya: restart, crash, atau Telegram yang tak terjangkau
tidak menghilangkan notifikasi (review #81, H1/M6). Satu baris per penerima, jadi penerima yang
gagal tidak membuat penerima lain menerima pesan ganda (H2). Notifikasi yang menunggu untuk satu
chat digabung jadi satu pesan, supaya tetap di bawah batas laju Telegram.
"""

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from taos.gateway.telegram import TelegramError
from taos.journal import db
from taos.journal.db import transaction

_log = logging.getLogger("taos.gateway")
MAX_PENDING = 200  # per chat; yang tertua dibuang dan jumlahnya disebut di pesan berikutnya
MAX_CHARS = 3500  # di bawah batas 4096 karakter Telegram, termasuk header
MAX_BACKOFF_S = 60


def enqueue(
    conn: sqlite3.Connection,
    recipients: Sequence[int],
    texts: Sequence[str],
    *,
    max_pending: int = MAX_PENDING,
) -> None:
    """Tambah notifikasi; dipanggil di dalam transaksi pemanggil."""
    now = datetime.now(UTC).isoformat()
    for chat_id in recipients:
        conn.executemany(
            "INSERT INTO notify_outbox (chat_id, text, created_at) VALUES (?, ?, ?)",
            [(chat_id, text[:MAX_CHARS], now) for text in texts],
        )
        _trim(conn, chat_id, max_pending)


def queue_texts(state_db: Path, recipients: Sequence[int], texts: Sequence[str]) -> None:
    """Untuk job di thread sendiri: koneksi sesaat, satu transaksi."""
    conn = db.open_database(state_db, "state")
    try:
        with transaction(conn):
            enqueue(conn, recipients, texts)
    finally:
        conn.close()


def queue_and_wait(
    state_db: Path,
    recipients: Sequence[int],
    texts: Sequence[str],
    *,
    timeout_s: float,
    poll_s: float = 0.1,
) -> bool:
    """Antrikan lalu tunggu (terbatas) sampai thread outbox mengirimnya; dipakai saat shutdown,
    sebelum outbox berhenti. False = masih di antrian (terkirim saat start berikutnya)."""
    conn = db.open_database(state_db, "state")
    try:
        with transaction(conn):
            after = int(
                conn.execute("SELECT COALESCE(MAX(id), 0) FROM notify_outbox").fetchone()[0]
            )
            enqueue(conn, recipients, texts)
        deadline = time.monotonic() + timeout_s
        while True:
            left = conn.execute("SELECT COUNT(*) FROM notify_outbox WHERE id > ?", (after,))
            if int(left.fetchone()[0]) == 0:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll_s)
    finally:
        conn.close()


def _trim(conn: sqlite3.Connection, chat_id: int, max_pending: int) -> None:
    excess = int(
        conn.execute(
            "SELECT COUNT(*) - ? FROM notify_outbox WHERE chat_id = ?", (max_pending, chat_id)
        ).fetchone()[0]
    )
    if excess <= 0:
        return
    conn.execute(
        "DELETE FROM notify_outbox WHERE id IN (SELECT id FROM notify_outbox WHERE chat_id = ?"
        " ORDER BY id LIMIT ?)",
        (chat_id, excess),
    )
    conn.execute(
        "INSERT INTO notify_dropped (chat_id, count) VALUES (?, ?)"
        " ON CONFLICT (chat_id) DO UPDATE SET count = count + excluded.count",
        (chat_id, excess),
    )


class Outbox:
    def __init__(
        self,
        state_db: Path,
        send: Callable[[int, str], object],
        *,
        header: str,
        min_interval_s: int = 1,
        sleep: Callable[[float], object] | None = None,
    ) -> None:
        self._conn = db.open_database(state_db, "state", check_same_thread=False)
        self._send = send
        self._header = header
        self._interval = min_interval_s
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self._failures = 0
        self._thread: threading.Thread | None = None

    def flush_once(self) -> bool:
        """Kirim satu pesan gabungan per chat yang menunggu. False bila tidak ada kemajuan."""
        chats = self._conn.execute(
            "SELECT DISTINCT chat_id FROM notify_outbox ORDER BY chat_id"
        ).fetchall()
        progressed = False
        failure: TelegramError | None = None
        for (chat_id,) in chats:
            try:
                progressed = self._flush_chat(int(chat_id)) or progressed
            except TelegramError as exc:
                # Chat lain tetap dicoba; jeda hanya bila tidak ada yang berhasil (r2, L3).
                if not self._discard_if_permanent(int(chat_id), exc):
                    failure = exc
        if progressed:
            self._failures = 0
        elif failure is not None:
            self._back_off(failure)
        return progressed

    def _flush_chat(self, chat_id: int) -> bool:
        ids, texts = self._batch(chat_id)
        if not ids:
            return False
        dropped = self._dropped(chat_id)
        self._send(chat_id, self._compose(texts, dropped))
        with transaction(self._conn):
            self._conn.executemany("DELETE FROM notify_outbox WHERE id = ?", [(i,) for i in ids])
            self._conn.execute(
                "UPDATE notify_dropped SET count = count - ? WHERE chat_id = ?", (dropped, chat_id)
            )
        self._sleep(self._interval)
        return True

    def _batch(self, chat_id: int) -> tuple[list[int], list[str]]:
        rows = self._conn.execute(
            "SELECT id, text FROM notify_outbox WHERE chat_id = ? ORDER BY id LIMIT 50",
            (chat_id,),
        ).fetchall()
        ids: list[int] = []
        texts: list[str] = []
        size = len(self._header) + 80  # ruang untuk keterangan "dropped"
        for row_id, text in rows:
            if texts and size + len(text) + 2 > MAX_CHARS:
                break
            ids.append(int(row_id))
            texts.append(str(text))
            size += len(text) + 2
        return ids, texts

    def _dropped(self, chat_id: int) -> int:
        row = self._conn.execute(
            "SELECT count FROM notify_dropped WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        return int(row[0]) if row else 0

    def _compose(self, texts: list[str], dropped: int) -> str:
        parts = [self._header]
        if dropped:
            parts.append(f"({dropped} older notification(s) dropped: outbox was full)")
        parts.extend(texts)
        return "\n\n".join(parts)

    def _discard_if_permanent(self, chat_id: int, exc: TelegramError) -> bool:
        if not exc.permanent:
            return False
        # Bot diblokir / chat tidak ada: tidak akan pernah terkirim, jangan tahan antrian.
        with transaction(self._conn):
            self._conn.execute("DELETE FROM notify_outbox WHERE chat_id = ?", (chat_id,))
        _log.error("notifications to chat %s discarded: %s", chat_id, exc)
        return True

    def _back_off(self, exc: TelegramError) -> None:
        self._failures += 1
        wait = exc.retry_after_s or min(MAX_BACKOFF_S, 2**self._failures)
        _log.warning("notification send failed: %s; retrying in %ss", exc, wait)
        self._sleep(wait)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="taos-outbox", daemon=True)
        self._thread.start()

    def stop(self, timeout_s: int = 5) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_s)
            if self._thread.is_alive():
                return  # masih di tengah sendMessage; daemon thread selesai bersama proses
            self._thread = None
        self._conn.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if not self.flush_once():
                    self._stop.wait(1)
            except Exception:
                _log.exception("outbox loop error")
                self._stop.wait(5)
