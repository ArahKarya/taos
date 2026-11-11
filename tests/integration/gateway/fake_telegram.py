"""Tiruan Bot API Telegram (httpx.MockTransport): antrian update masuk, pesan keluar tercatat."""

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

TOKEN = "123456:FAKE-telegram-token-must-not-leak"
OPERATOR = 1001


@dataclass
class FakeTelegram:
    updates: list[dict[str, Any]] = field(default_factory=list)
    sent: list[dict[str, Any]] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    edits: list[dict[str, Any]] = field(default_factory=list)
    fail_next: int = 0
    fail_edit: int = 0
    rate_limited: int = 0
    _next_id: int = 1

    def message(
        self, text: str, *, user: int = OPERATOR, chat: int | None = None, age_s: int = 0
    ) -> None:
        self.updates.append({
            "update_id": self._next_id,
            "message": {
                "message_id": self._next_id,
                "date": int(time.time()) - age_s,
                "from": {"id": user, "is_bot": False},
                "chat": {"id": user if chat is None else chat, "type": "private"},
                "text": text,
            },
        })  # fmt: skip
        self._next_id += 1

    def replies(self) -> list[str]:
        return [m["text"] for m in self.sent]

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert path.startswith(f"/bot{TOKEN}/"), path
        method = path.rsplit("/", 1)[1]
        self.calls.append(method)
        if self.fail_next:
            self.fail_next -= 1
            raise httpx.ConnectError("blocked by ISP", request=request)
        if self.rate_limited:
            self.rate_limited -= 1
            return httpx.Response(429, json={"ok": False, "error_code": 429,
                                             "parameters": {"retry_after": 3}})  # fmt: skip
        body = json.loads(request.content or b"{}")
        if method == "getUpdates":
            offset = body.get("offset", 0)
            pending = [u for u in self.updates if u["update_id"] >= offset]
            return httpx.Response(200, json={"ok": True, "result": pending})
        if method == "sendMessage":
            self.sent.append(body)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": len(self.sent)}})
        if method == "editMessageText":
            return self._edit(body)
        return httpx.Response(404, json={"ok": False, "description": "Not Found"})

    def _edit(self, body: dict[str, Any]) -> httpx.Response:
        """Edit mengganti teks pesan terkirim (message_id = urutan di `sent`)."""
        index = int(body.get("message_id", 0)) - 1
        if self.fail_edit or not 0 <= index < len(self.sent):
            self.fail_edit = max(self.fail_edit - 1, 0)
            error = {"ok": False, "error_code": 400, "description": "Bad Request: message to edit"}
            return httpx.Response(400, json=error)
        self.edits.append(body)
        self.sent[index] = {**self.sent[index], "text": body["text"]}
        return httpx.Response(200, json={"ok": True, "result": True})
