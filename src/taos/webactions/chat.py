"""Chat operator dari web (U3): desk agent YANG SAMA dengan chat operator Telegram.

Web chat = operator chat: `AgentDesk` yang sama (toolset `gateway.telegram.toolsets`, antrian 3,
aturan sibuk, budget LLM harian, review memori, diinterupsi kill/panic). Desk tidak tahu ada web:
`WebChannel` adalah kanal pesan (`MessageChannel`) yang mengarahkan chat id web ke tabel
`web_chat_turns` dan chat id lain ke Telegram. Placeholder "Thinking..." = giliran baru
(`pending`), edit placeholder = jawaban (`done`).

Chat id web berada di rentang negatif yang tidak pernah dipakai Telegram untuk chat privat
(router Telegram hanya menerima chat privat = id user positif); satu id per login, sehingga tiap
operator punya sesi agent sendiri seperti satu chat Telegram.
"""

import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from taos.config.schema import TaosConfig
from taos.gateway.agent_chat import AgentFactory, build_agent_factory
from taos.gateway.base import IncomingMessage, MessageChannel, SendResult
from taos.journal import db
from taos.journal.db import transaction
from taos.llm.types import ModelClient
from taos.runtime import TradingRuntime
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import Outcome, new_id

WEB_CHAT_BASE = -(10**15)
MAX_LOGINS = 1000


FORBIDDEN_WEB_TOOLSETS = frozenset({"delegate", "skill"})


def web_toolsets(config: TaosConfig) -> tuple[str, ...]:
    """Toolset chat web (review M2): `dashboard.chat_toolsets` IRISAN toolset Telegram (web tidak
    pernah melebihi chat operator Telegram), tanpa delegate/skill, dan tanpa trade kecuali
    `dashboard.chat_allow_trade: true`."""
    settings = config.dashboard
    allowed = set(config.gateway.telegram.toolsets) - FORBIDDEN_WEB_TOOLSETS
    if not settings.chat_allow_trade:
        allowed.discard("trade")
    return tuple(t for t in settings.chat_toolsets if t in allowed)


def web_factory_for(
    runtime: TradingRuntime, config: TaosConfig, model: ModelClient
) -> Callable[[int], AgentFactory | None]:
    """`factory_for` desk operator: chat web memakai agent dengan `web_toolsets`, chat lain
    (Telegram) tetap factory desk biasa."""
    web = build_agent_factory(runtime, config, model, toolsets=web_toolsets(config))
    return lambda chat: web if WebChannel.is_web(chat) else None


class Desk(Protocol):
    def submit(self, message: IncomingMessage) -> str | None: ...

    def reset(self, chat: int) -> None: ...


def _utcnow() -> datetime:
    return datetime.now(UTC)


class WebChannel:
    """`MessageChannel` untuk desk: chat web -> tabel giliran, chat lain -> kanal Telegram."""

    def __init__(
        self,
        state_db: Path,
        telegram: MessageChannel | None = None,
        *,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._state_db = state_db
        self._telegram = telegram
        self._clock = clock
        self._lock = threading.Lock()
        self._chats: dict[str, int] = {}
        self._pending: dict[int, tuple[str, str, str | None, str | None]] = {}
        self._turns: dict[int, str] = {}  # message id placeholder -> id giliran
        self._next_message = 1
        self.session_of: Callable[[int], str | None] = lambda _chat: None

    def attach_telegram(self, telegram: MessageChannel) -> None:
        self._telegram = telegram

    def chat_id(self, login: str) -> int:
        with self._lock:
            found = self._chats.get(login)
            if found is None:
                if len(self._chats) >= MAX_LOGINS:
                    raise Refused("chat_unavailable", "too many web chat identities")
                found = WEB_CHAT_BASE - len(self._chats)
                self._chats[login] = found
            return found

    @staticmethod
    def is_web(chat: int) -> bool:
        return chat <= WEB_CHAT_BASE

    def expect(self, chat: int, turn: tuple[str, str, str | None, str | None]) -> None:
        """Giliran berikut chat ini: (id giliran, login, node, action_id); dipanggil di bawah
        kunci per chat sebelum `desk.submit`."""
        with self._lock:
            self._pending[chat] = turn

    def drop(self, chat: int) -> None:
        with self._lock:
            self._pending.pop(chat, None)

    # --- MessageChannel ---------------------------------------------------------------------

    def send(self, chat_id: int, text: str) -> SendResult:
        if not self.is_web(chat_id):
            if self._telegram is None:
                return SendResult()
            return self._telegram.send(chat_id, text)
        with self._lock:
            turn = self._pending.pop(chat_id, None)
            message = self._next_message
            self._next_message += 1
        if turn is None:  # pesan desk tanpa giliran (mis. jawaban sibuk): dibuang
            return SendResult()
        del text  # placeholder "Thinking...": giliran sudah `pending` sejak `record_prompt`
        with self._lock:
            self._turns[message] = turn[0]
        return SendResult(message)

    def edit_message(self, chat_id: int, message_id: int, text: str) -> None:
        if not self.is_web(chat_id):
            if self._telegram is not None:
                self._telegram.edit_message(chat_id, message_id, text)
            return
        with self._lock:
            turn = self._turns.pop(message_id, None)
        if turn is not None:
            self._finish(turn, text, self.session_of(chat_id))

    # --- tabel ------------------------------------------------------------------------------

    def record_prompt(self, turn_id: str, login: str, node: str | None, action_id: str,
                      prompt: str) -> None:  # fmt: skip
        with closing(db.open_database(self._state_db, "state")) as conn, transaction(conn):
            conn.execute(
                "INSERT INTO web_chat_turns (id, login, node, action_id, prompt, status,"
                " created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (turn_id, login, node, action_id, prompt, self._clock().isoformat()),
            )

    def _finish(self, turn_id: str, reply: str, session: str | None) -> None:
        status = "failed" if reply.startswith("The agent failed") else "done"
        with closing(db.open_database(self._state_db, "state")) as conn, transaction(conn):
            conn.execute(
                "UPDATE web_chat_turns SET reply = ?, status = ?, session_id = ?, finished_at = ?"
                " WHERE id = ?",
                (reply, status, session, self._clock().isoformat(), turn_id),
            )

    def discard(self, turn_id: str, reason: str) -> None:
        with closing(db.open_database(self._state_db, "state")) as conn, transaction(conn):
            conn.execute(
                "UPDATE web_chat_turns SET reply = ?, status = 'failed', finished_at = ?"
                " WHERE id = ?",
                (reason, self._clock().isoformat(), turn_id),
            )


class ChatActions:
    def __init__(
        self,
        channel: WebChannel,
        desk: Desk | None,
        *,
        toolsets: tuple[str, ...] = (),
        allow_trade: bool = False,
    ) -> None:
        self._channel = channel
        self._desk = desk
        self._toolsets = toolsets
        self._allow_trade = allow_trade
        self._locks: dict[int, threading.Lock] = {}
        self._guard = threading.Lock()

    @property
    def available(self) -> bool:
        return self._desk is not None

    def executors(self) -> dict[str, Executor]:
        return {"chat": self.chat, "chat-new": self.chat_new}

    def _lock(self, chat: int) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(chat, threading.Lock())

    def chat(self, params: dict[str, object], ctx: Context) -> Outcome:
        desk = self._require()
        chat = self._channel.chat_id(ctx.identity.login)
        turn_id = new_id("t")
        message = IncomingMessage(user_id=chat, chat_id=chat, chat_type="web",
                                  text=str(params["text"]), sent_at=int(time.time()))  # fmt: skip
        with self._lock(chat):
            self._channel.record_prompt(turn_id, ctx.identity.login, ctx.identity.node,
                                        ctx.action_id, message.text)  # fmt: skip
            self._channel.expect(chat, (turn_id, ctx.identity.login, ctx.identity.node,
                                        ctx.action_id))  # fmt: skip
            refusal = desk.submit(message)
            self._channel.drop(chat)
        if refusal is not None:
            self._channel.discard(turn_id, refusal)
            code = "llm_budget" if refusal.startswith("Not now") else "agent_busy"
            raise Refused(code, refusal)
        return Outcome("accepted", "queued", {"turn_id": turn_id})

    def chat_new(self, _params: dict[str, object], ctx: Context) -> Outcome:
        self._require().reset(self._channel.chat_id(ctx.identity.login))
        return Outcome("done", "reset", {})

    def _require(self) -> Desk:
        if self._desk is None:
            raise Refused("chat_unavailable", "this daemon has no operator chat (LLM not set up)")
        if "trade" in self._toolsets and not self._allow_trade:
            raise Refused("chat_trade_tools_disabled", "trade tools are not allowed in web chat")
        return self._desk


__all__ = ["WEB_CHAT_BASE", "ChatActions", "WebChannel"]
