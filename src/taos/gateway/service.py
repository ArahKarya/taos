"""Loop gateway di daemon: poll → perintah → balas. Gagal jaringan = backoff, tidak pernah
menghentikan jalur trading (gateway berjalan di thread sendiri)."""

import logging
import threading
from collections.abc import Callable

from taos.gateway.base import GatewayAdapter
from taos.gateway.commands import CommandRouter
from taos.gateway.telegram import TelegramError

_log = logging.getLogger("taos.gateway")
MIN_BACKOFF_S = 2
MAX_BACKOFF_S = 60


class GatewayService:
    def __init__(
        self,
        adapter: GatewayAdapter,
        router: CommandRouter,
        *,
        poll_interval_s: int = 3,
        sleep: Callable[[float], object] | None = None,
    ) -> None:
        self._adapter = adapter
        self._router = router
        self._interval = poll_interval_s
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self._backoff = 0
        self._thread: threading.Thread | None = None

    def poll_once(self) -> None:
        try:
            messages = self._adapter.poll()
        except TelegramError as exc:
            self._backoff = min(MAX_BACKOFF_S, max(MIN_BACKOFF_S, self._backoff * 2))
            wait = self._adapter.retry_after_s or self._backoff
            _log.warning("gateway poll failed: %s; retrying in %ss", exc, wait)
            self._sleep(wait)
            return
        self._backoff = 0
        for message in messages:
            reply = self._router.handle(message)
            if reply is None:
                continue
            try:
                self._adapter.send(message.chat_id, reply)
            except TelegramError as exc:
                _log.warning("gateway reply failed: %s", exc)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="taos-gateway", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(10)
            self._thread = None

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                _log.exception("gateway loop error")
            self._stop.wait(self._interval)
