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


class GatewayAdapter(Protocol):
    retry_after_s: int

    def poll(self) -> list[IncomingMessage]: ...

    def send(self, chat_id: int, text: str) -> None: ...
