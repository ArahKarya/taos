"""Kontrak adapter gateway (FR-GW-01)."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class IncomingMessage:
    user_id: int
    chat_id: int
    chat_type: str
    text: str
    sent_at: int  # detik epoch dari platform


@dataclass(frozen=True)
class SendResult:
    """Id pesan terakhir yang terkirim (teks panjang dipecah); None bila platform tidak memberi."""

    message_id: int | None = None


class MessageChannel(Protocol):
    """Kirim dan edit: cukup untuk placeholder yang diedit menjadi jawaban akhir."""

    def send(self, chat_id: int, text: str) -> SendResult: ...

    def edit_message(self, chat_id: int, message_id: int, text: str) -> None: ...


class GatewayAdapter(MessageChannel, Protocol):
    retry_after_s: int

    def poll(self) -> list[IncomingMessage]: ...
