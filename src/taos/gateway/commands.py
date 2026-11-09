"""Perintah operator lewat gateway (FR-GW-03, FR-GW-04).

- Hanya user di `allowed_user_ids`, dan hanya di chat privat dengan user itu (status tidak bocor
  ke grup). Pesan orang lain diabaikan; yang dicatat hanya ID-nya, bukan isinya.
- `/kill` dan `/panic` dieksekusi langsung lewat `DaemonControl`, tanpa antrian agent.
- `/panic` dan `/resume` butuh konfirmasi kedua: kode acak sekali pakai, kedaluwarsa 60 detik.
- Pesan yang tertunda saat daemon mati (lebih tua dari 2 menit) tidak dieksekusi buta.
"""

import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from taos.config.profile import ProfilePaths
from taos.gateway.base import IncomingMessage
from taos.rpc.handlers import DaemonControl
from taos.skills.loader import load_strategies

_log = logging.getLogger("taos.gateway")
CONFIRM_TTL_S = 60
MAX_MESSAGE_AGE_S = 120
HELP = (
    "TAOS commands:\n"
    "/status · /positions · /pnl [today|7d|30d|all] · /strategies · /why <order id>\n"
    "/kill [venue] · /panic [venue] (confirm) · /resume [venue] (confirm)\n"
    "/confirm <code> · /help"
)
FreeText = Callable[[IncomingMessage], str]


@dataclass(frozen=True)
class _Pending:
    action: str
    venue: str | None
    expires: float


class CommandRouter:
    def __init__(
        self,
        control: DaemonControl,
        paths: ProfilePaths,
        *,
        allowed_user_ids: tuple[int, ...],
        free_text: FreeText | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._control = control
        self._paths = paths
        self._allowed = frozenset(allowed_user_ids)
        self._free_text = free_text
        self._clock = clock
        self._pending: dict[tuple[int, str], _Pending] = {}

    def handle(self, message: IncomingMessage) -> str | None:
        """Balasan untuk pesan ini, atau None bila pesan diabaikan (bukan operator)."""
        if message.user_id not in self._allowed or message.chat_id != message.user_id:
            _log.warning("ignored gateway message from user %s (not allowed)", message.user_id)
            return None
        if message.sent_at and self._clock() - message.sent_at > MAX_MESSAGE_AGE_S:
            return "Ignored: message too old (sent while TAOS was down). Send it again."
        try:
            return self._dispatch(message)
        except ValueError as exc:
            return f"Refused: {exc}"
        except Exception:
            _log.exception("gateway command failed")
            return "Command failed; see the daemon log."

    def _dispatch(self, message: IncomingMessage) -> str:
        text = message.text.strip()
        if not text.startswith("/"):
            if self._free_text is None:
                return "Free chat with the agent is not enabled yet. Use commands:\n" + HELP
            return self._free_text(message)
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
            "start": lambda _a: HELP,
        }
        if name in simple:
            return simple[name](arg)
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

    # --- kendali ---------------------------------------------------------------------------

    def _kill(self, venue: str | None) -> str:
        done = _json(self._control.kill)({"venue": venue} if venue else {})
        return (
            f"Kill switch ON ({venue or 'global'}). {done['cancelled']} order(s) cancelled;"
            " protective stops stay active. Undo: /resume"
        )

    def _ask(self, user: int, action: str, venue: str | None) -> str:
        code = f"{secrets.randbelow(10**6):06d}"
        self._pending[(user, code)] = _Pending(action, venue, self._clock() + CONFIRM_TTL_S)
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
