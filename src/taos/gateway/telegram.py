"""Adapter Telegram lewat Bot API mentah (B27): `httpx`, short-poll `getUpdates`.

- Library Telegram populer berlisensi LGPL (aturan #8), jadi Bot API dipanggil langsung.
- URL Bot API memuat token: token didaftarkan ke redaksi log, logger `httpx`/`httpcore` (yang
  mencatat URL request) dibatasi ke WARNING, dan pesan error tidak pernah memuat URL.
- `base_url` bisa diatur: `api.telegram.org` diblokir dari jaringan rumah (B19/B27); jalurnya
  urusan operator.
"""

import logging
from collections.abc import Callable
from typing import Any, cast

import httpx

from taos.gateway.base import IncomingMessage, SendResult
from taos.obs.logging import register_secret

DEFAULT_BASE_URL = "https://api.telegram.org"
MAX_TEXT = 4000  # batas Telegram 4096
REQUEST_TIMEOUT_S = 15
MAX_RETRY_AFTER_S = 300

for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)


class TelegramError(RuntimeError):
    """Panggilan Bot API gagal; pesan tanpa URL (URL memuat token).

    `status` dan `retry_after_s` ada di exception (bukan atribut adapter) karena thread polling
    dan thread outbox memakai adapter yang sama (review #81, M2).
    """

    def __init__(self, message: str, *, status: int | None = None, retry_after_s: int = 0) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after_s = retry_after_s

    @property
    def permanent(self) -> bool:
        """Bot diblokir (403) atau chat tidak ada: mengulang tidak akan pernah berhasil. 400 lain
        (mis. teks rusak) tidak dianggap permanen agar antrian kill switch tidak ikut terhapus."""
        return self.status == 403 or (self.status == 400 and "chat not found" in str(self))


class TelegramAdapter:
    def __init__(
        self,
        token: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.Client | None = None,
        poll_timeout_s: int = 0,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        register_secret(token)
        self._base = f"{base_url.rstrip('/')}/bot{token}"
        self._client = client or httpx.Client(trust_env=False)
        self._poll_timeout = poll_timeout_s
        self._offset = 0
        self.retry_after_s = 0
        del sleep  # jeda diatur oleh layanan, bukan adapter

    def close(self) -> None:
        self._client.close()

    def poll(self) -> list[IncomingMessage]:
        payload: dict[str, object] = {
            "offset": self._offset,
            "timeout": self._poll_timeout,
            "allowed_updates": ["message"],
        }
        result = self._call("getUpdates", payload, timeout=self._poll_timeout + REQUEST_TIMEOUT_S)
        messages: list[IncomingMessage] = []
        rows = cast("list[object]", result) if isinstance(result, list) else []
        for raw in rows:
            update = cast("dict[str, Any]", raw)
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                # Offset maju untuk setiap update, juga yang diabaikan: tidak diproses dua kali.
                self._offset = max(self._offset, update_id + 1)
            message = _message(update.get("message"))
            if message is not None:
                messages.append(message)
        return messages

    def send(self, chat_id: int, text: str) -> SendResult:
        message_id: int | None = None
        for chunk in _chunks(text):
            result = self._call(
                "sendMessage",
                {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True},
                timeout=REQUEST_TIMEOUT_S,
            )
            message_id = _message_id(result)
        return SendResult(message_id)

    def edit_message(self, chat_id: int, message_id: int, text: str) -> None:
        """editMessageText untuk potongan pertama; sisa teks panjang dikirim sebagai pesan baru.
        Edit gagal -> TelegramError, dan tidak ada potongan sisa yang terkirim (pemanggil
        mengirim ulang seluruh teks)."""
        first, *rest = _chunks(text)
        self._call(
            "editMessageText",
            {"chat_id": chat_id, "message_id": message_id, "text": first,
             "disable_web_page_preview": True},
            timeout=REQUEST_TIMEOUT_S,
        )  # fmt: skip
        if rest:
            self.send(chat_id, "".join(rest))

    def _call(self, method: str, payload: dict[str, object], *, timeout: float) -> object:
        self.retry_after_s = 0
        try:
            response = self._client.post(f"{self._base}/{method}", json=payload, timeout=timeout)
        except Exception as exc:  # termasuk InvalidURL; pesan tidak boleh memuat URL bertoken
            raise TelegramError(f"{method}: {type(exc).__name__}") from None
        try:
            raw = response.json()
        except ValueError:
            raw = None
        if not isinstance(raw, dict):
            raise TelegramError(
                f"{method}: HTTP {response.status_code}, unreadable body",
                status=response.status_code,
            )
        body = cast("dict[str, Any]", raw)
        if response.status_code == 429:
            retry = cast("dict[str, Any]", body.get("parameters") or {}).get("retry_after")
            # Dibatasi: relay yang rusak tidak boleh membungkam gateway berjam-jam.
            wait = min(retry, MAX_RETRY_AFTER_S) if isinstance(retry, int) else 30
            self.retry_after_s = wait
            raise TelegramError(
                f"{method}: HTTP 429, retry after {wait}s", status=429, retry_after_s=wait
            )
        if not body.get("ok"):
            description = str(body.get("description", ""))[:120]
            raise TelegramError(
                f"{method}: HTTP {response.status_code} {description}".strip(),
                status=response.status_code,
            )
        return body.get("result")


def _chunks(text: str) -> list[str]:
    return [text[start : start + MAX_TEXT] for start in range(0, max(len(text), 1), MAX_TEXT)]


def _message_id(result: object) -> int | None:
    if not isinstance(result, dict):
        return None
    value = cast("dict[str, Any]", result).get("message_id")
    return value if isinstance(value, int) else None


def _message(raw: object) -> IncomingMessage | None:
    if not isinstance(raw, dict):
        return None
    message = cast("dict[str, Any]", raw)
    sender = cast("dict[str, Any]", message.get("from") or {})
    chat = cast("dict[str, Any]", message.get("chat") or {})
    text, user, chat_id = message.get("text"), sender.get("id"), chat.get("id")
    if not isinstance(text, str) or not isinstance(user, int) or not isinstance(chat_id, int):
        return None
    sent_at = message.get("date")
    return IncomingMessage(
        user, chat_id, str(chat.get("type", "")), text, sent_at if isinstance(sent_at, int) else 0
    )
