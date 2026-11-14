"""Perintah operator lewat gateway (FR-GW-03, FR-GW-04).

- Hanya user di `allowed_user_ids`, dan hanya di chat privat dengan user itu (status tidak bocor
  ke grup). Pesan orang lain diabaikan; yang dicatat hanya ID-nya, bukan isinya.
- `/kill` dan `/panic` dieksekusi langsung lewat `DaemonControl`, tanpa antrian agent.
- `/panic` dan `/resume` butuh konfirmasi kedua: kode acak sekali pakai, kedaluwarsa 60 detik.
- Pesan yang tertunda saat daemon mati (lebih tua dari 2 menit) tidak dieksekusi buta.
"""

import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, cast

from taos.config.profile import ProfilePaths
from taos.gateway.base import IncomingMessage
from taos.gateway.memory_command import memory_command
from taos.marketdata.source import TIMEFRAMES
from taos.pipeline.views import board_summary
from taos.review.regime_view import regime_text
from taos.review.render import review_text
from taos.rpc.handlers import DaemonControl
from taos.skills.loader import load_strategies

_log = logging.getLogger("taos.gateway")
CONFIRM_TTL_S = 60
MAX_PENDING_PER_USER = 5
MAX_MESSAGE_AGE_S = 120
MAX_CLOCK_SKEW_S = 120
STRANGER_LOG_EVERY_S = 3600
REGIME_COOLDOWN_S = 20  # /market_regime mengambil candle dari bursa: jangan dibanjiri
HELP = (
    "TAOS commands:\n"
    "/status · /positions · /pnl [today|7d|30d|all] · /strategies · /why <order id>\n"
    "/board (pipeline runs; proposals only, never orders)\n"
    "/trade_review [n] (tinjauan trade tertutup) · /market_regime [timeframe] (baca-saja)\n"
    "/kill [venue] · /panic [venue] (confirm) · /resume [venue] (confirm)\n"
    "/confirm <code> · /memory [accept|reject <id>] · /new (fresh chat) · /help\n"
    "Any other text goes to the agent (if an LLM is configured)."
)


class Desk(Protocol):
    """Chat bebas ke agent (AgentDesk); None = LLM tidak dikonfigurasi."""

    def submit(self, message: IncomingMessage) -> str | None: ...

    def interrupt(self, reason: str) -> None: ...

    def reset(self, chat: int) -> None: ...


@dataclass(frozen=True)
class _Pending:
    action: str
    venue: str | None
    expires: float


class CommandRouter:
    def __init__(  # noqa: PLR0913 - titik perakitan, semua keyword-only kecuali dua pertama
        self,
        control: DaemonControl,
        paths: ProfilePaths,
        *,
        allowed_user_ids: tuple[int, ...],
        desk: Desk | None = None,
        clock: Callable[[], float] = time.time,
        reply: Callable[[int, str], object] | None = None,
    ) -> None:
        self._control = control
        self._paths = paths
        self._allowed = frozenset(allowed_user_ids)
        self._desk = desk
        self._clock = clock
        self._pending: dict[tuple[int, str], _Pending] = {}
        self._strangers: dict[int, float] = {}
        self._regime_at: float | None = None
        # Pembacaan regime memanggil bursa: dengan `reply`, ia jalan di thread sendiri supaya
        # /kill dan /panic di thread gateway tidak menunggu bursa yang lambat.
        self._reply = reply
        self._regime_running = False
        self._regime_guard = threading.Lock()

    def handle(self, message: IncomingMessage) -> str | None:
        """Balasan untuk pesan ini, atau None bila pesan diabaikan (bukan operator)."""
        if message.user_id not in self._allowed or message.chat_id != message.user_id:
            self._note_stranger(message.user_id)
            return None
        # Hanya nama perintah dari operator, tanpa isi: cukup untuk menelusuri "kok tidak dibalas".
        _log.info("gateway: %s from operator %s", _kind(message.text), message.user_id)
        stale = self._staleness(message.sent_at)
        if stale:
            return stale
        try:
            return self._dispatch(message)
        except ValueError as exc:
            return f"Refused: {exc}"
        except Exception:
            _log.exception("gateway command failed")
            return "Command failed; see the daemon log."

    def _note_stranger(self, user: int) -> None:
        """Satu baris log per ID per jam: nama bot mudah ditemukan, log tidak boleh dibanjiri."""
        now = self._clock()
        if now - self._strangers.get(user, -STRANGER_LOG_EVERY_S) >= STRANGER_LOG_EVERY_S:
            self._strangers[user] = now
            _log.warning("ignored gateway messages from user %s (not allowed)", user)

    def _staleness(self, sent_at: int) -> str | None:
        """Pesan basi (tertunda saat daemon mati), tanpa waktu, atau dari 'masa depan' (jam
        mesin ini tertinggal) tidak dieksekusi."""
        if sent_at <= 0:
            return "Ignored: message has no timestamp (too old to trust). Send it again."
        age = self._clock() - sent_at
        if age > MAX_MESSAGE_AGE_S:
            return "Ignored: message too old (sent while TAOS was down). Send it again."
        if age < -MAX_CLOCK_SKEW_S:
            return "Ignored: message time is ahead of this machine's clock; check NTP on the Pi."
        return None

    def _dispatch(self, message: IncomingMessage) -> str | None:  # noqa: PLR0911 - satu cabang per perintah
        text = message.text.strip()
        if not text.startswith("/"):
            if self._desk is None:
                return "Free chat needs an LLM in this profile (llm + key). Use commands:\n" + HELP
            return self._desk.submit(message)
        command, *args = text.split()
        name = command[1:].split("@", 1)[0].lower()
        arg = args[0] if args else None
        simple: dict[str, Callable[[str | None], str]] = {
            "status": lambda _a: self._status(),
            "positions": lambda _a: self._positions(),
            "pnl": self._pnl,
            "strategies": lambda _a: self._strategies(),
            "why": self._why,
            "kill": self._kill,
            "help": lambda _a: HELP,
            "new": lambda _a: self._new(message.chat_id),
            "start": lambda _a: HELP,
            "memory": lambda _a: memory_command(self._paths.state_db, args),
            "board": lambda _a: board_summary(self._paths.state_db),
            "trade_review": self._trade_review,
        }
        if name in simple:
            return simple[name](arg)
        if name == "market_regime":
            return self._market_regime(message.chat_id, arg)
        if name in {"panic", "resume"}:
            return self._ask(message.user_id, name, arg)
        if name == "confirm":
            return self._confirm(message.user_id, arg)
        return "Unknown command.\n" + HELP

    # --- baca ------------------------------------------------------------------------------

    def _status(self) -> str:
        state = _json(self._control.status)({})
        daemon: dict[str, Any] = state["daemon"]
        kill = state["global_mode"] or ", ".join(
            f"{v}={m}" for v, m in state["venue_modes"].items()
        ) or "off"  # fmt: skip
        lines = [
            f"kill switch: {kill} | mode {daemon['mode']} | venue {daemon['venue']}",
            f"open orders: {state['open_orders']} | uptime {daemon['uptime_s']}s",
        ]
        for venue, outcome in state["reconciliation"].items():
            lines.append(f"reconciliation {venue}: {outcome['status']}")
        lines.extend(_position_line(p) for p in state["positions"])
        return "\n".join(lines)

    def _positions(self) -> str:
        rows = _json(self._control.positions)({})["positions"]
        return "\n".join(_position_line(p) for p in rows) or "No open positions."

    def _pnl(self, period: str | None) -> str:
        result = _json(self._control.pnl)({"period": period or "today"})
        change = result.get("change")
        lines = [
            f"realized (all time): {result['realized_total']}",
            f"equity: {result['equity'] or 'not recorded yet'}",
        ]
        if change is not None:
            lines.append(f"equity change ({result['period']}): {change}")
        return "\n".join(lines)

    def _strategies(self) -> str:
        report = load_strategies(self._paths.skills)
        lines = [
            f"{s.spec.name} · {s.spec.status} · {s.spec.decision_mode} · {s.spec.timeframe}"
            for s in report.strategies
        ]
        lines.extend(f"(not loaded) {path.parent.name}: {error}" for path, error in report.errors)
        return "\n".join(lines) or "No strategies in this profile."

    def _why(self, order: str | None) -> str:
        if not order:
            raise ValueError("usage: /why <order id>")
        found = _json(self._control.why)({"order": order})
        return "\n".join(f"{key}: {value}" for key, value in found.items())

    def _trade_review(self, count: str | None) -> str:
        params: dict[str, object] = {}
        if count is not None:
            if not count.isdecimal():
                raise ValueError("usage: /trade_review [jumlah trade, 1-200]")
            params["limit"] = int(count)
        return review_text(_json(self._control.trade_review)(params))

    def _market_regime(self, chat: int, timeframe: str | None) -> str:
        if timeframe is not None and timeframe not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {', '.join(TIMEFRAMES)}")
        now = self._clock()
        if self._regime_at is not None and now - self._regime_at < REGIME_COOLDOWN_S:
            wait = int(REGIME_COOLDOWN_S - (now - self._regime_at)) + 1
            return f"Tunggu {wait} detik sebelum /market_regime berikutnya."
        self._regime_at = now
        if self._reply is None:
            return self._regime_text(timeframe)
        with self._regime_guard:
            if self._regime_running:
                return "Pembacaan regime sebelumnya masih berjalan; hasilnya menyusul."
            self._regime_running = True
        threading.Thread(
            target=self._regime_job, args=(chat, timeframe), name="taos-gateway-regime",
            daemon=True,
        ).start()  # fmt: skip
        return "Membaca regime pasar (paling lama 6 detik), hasilnya menyusul..."

    def _regime_text(self, timeframe: str | None) -> str:
        params: dict[str, object] = {"timeframe": timeframe} if timeframe else {}
        return regime_text(_json(self._control.regime)(params))

    def _regime_job(self, chat: int, timeframe: str | None) -> None:
        try:
            text = self._regime_text(timeframe)
        except ValueError as exc:
            text = f"Refused: {exc}"
        except Exception:
            _log.exception("gateway regime read failed")
            text = "Command failed; see the daemon log."
        finally:
            with self._regime_guard:
                self._regime_running = False
        try:
            if self._reply is not None:
                self._reply(chat, text)
        except Exception:
            _log.exception("gateway regime reply failed")

    # --- kendali ---------------------------------------------------------------------------

    def _new(self, chat: int) -> str:
        if self._desk is None:
            return "Free chat is not enabled in this profile."
        self._desk.reset(chat)
        return "Started a new conversation."

    def _interrupt(self, why: str) -> None:
        if self._desk is not None:
            self._desk.interrupt(why)  # giliran agent berhenti; kendali tidak menunggu agent

    def _kill(self, venue: str | None) -> str:
        self._interrupt("kill switch")
        done = _json(self._control.kill)({"venue": venue} if venue else {})
        return (
            f"Kill switch ON ({venue or 'global'}). {done['cancelled']} order(s) cancelled;"
            " protective stops stay active. Undo: /resume"
        )

    def _ask(self, user: int, action: str, venue: str | None) -> str:
        now = self._clock()
        self._pending = {k: p for k, p in self._pending.items() if p.expires >= now}
        mine = [k for k in self._pending if k[0] == user]
        for key in mine[: max(0, len(mine) - MAX_PENDING_PER_USER + 1)]:
            del self._pending[key]  # yang paling lama dibuang; dict menjaga urutan sisip
        code = f"{secrets.randbelow(10**6):06d}"
        self._pending[(user, code)] = _Pending(action, venue, now + CONFIRM_TTL_S)
        effect = (
            "cancels ALL orders and closes ALL positions at market"
            if action == "panic"
            else "turns the kill switch OFF and re-enables trading"
        )
        return f"/{action} {venue or ''} {effect}. To proceed send: /confirm {code} (60 s)"

    def _confirm(self, user: int, code: str | None) -> str:
        pending = self._pending.pop((user, code or ""), None)
        if pending is None or pending.expires < self._clock():
            return "Unknown or expired confirmation code."
        params: dict[str, object] = {"venue": pending.venue} if pending.venue else {}
        if pending.action == "panic":
            self._interrupt("panic")
            done = _json(self._control.panic)(params)
            return (
                f"Panic ON. {done['cancelled']} order(s) cancelled, {done['closed']} position(s)"
                f" closed, {done['remaining_positions']} still open."
            )
        state = _json(self._control.resume)(params)
        still = state["global_mode"] or ", ".join(
            f"{v}={m}" for v, m in state["venue_modes"].items()
        )
        return "Kill switch OFF." + (f" Still active: {still}" if still else "")


def _json(
    method: Callable[[dict[str, object]], dict[str, object]],
) -> Callable[..., dict[str, Any]]:
    """Hasil DaemonControl adalah struktur JSON; di sini dibaca sebagai dict bebas."""

    def run(params: dict[str, object]) -> dict[str, Any]:
        return cast("dict[str, Any]", method(params))

    return run


def _position_line(row: dict[str, str]) -> str:
    return (
        f"{row['venue']} {row['symbol']} qty={row['qty']} entry={row['avg_entry']}"
        f" stop={row['stop']} ({row['stop_mode']})"
    )


def _kind(text: str) -> str:
    word = text.strip().split(maxsplit=1)[0] if text.strip() else ""
    if not word.startswith("/"):
        return "free text"
    command = word.split("@", 1)[0][:32]
    return command if command[1:].isalnum() else "/<invalid>"
