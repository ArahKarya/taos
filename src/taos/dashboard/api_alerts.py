"""Peringatan overview API v1 (U1): kondisi yang perlu dilihat operator sekarang.

Masukan sudah dibaca `api_overview`; modul ini hanya memutuskan kode/severity/pesan, deterministik.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from taos.dashboard.apictx import ProfileContext
from taos.dashboard.apijson import age_s, safe_text
from taos.risk.killswitch import KillState

type Json = dict[str, object]
type Row = tuple[object, ...]

STALE_PNL = timedelta(minutes=10)
NEAR_LIMIT = Decimal("0.8")
_HUNDRED = Decimal(100)


def pct_of(part: Decimal | None, whole: Decimal | None) -> Decimal | None:
    if part is None or whole is None or whole <= 0:
        return None
    return max(part, Decimal(0)) / whole * _HUNDRED


@dataclass(frozen=True)
class Equity:
    value: Decimal | None
    at: str | None
    realized: Decimal | None
    unrealized: Decimal | None
    day_start: Decimal | None
    peak: Decimal | None

    @property
    def loss_today_pct(self) -> Decimal | None:
        if self.value is None or self.day_start is None:
            return None
        return pct_of(self.day_start - self.value, self.day_start)

    @property
    def drawdown_pct(self) -> Decimal | None:
        if self.value is None or self.peak is None:
            return None
        return pct_of(self.peak - self.value, self.peak)


@dataclass(frozen=True)
class LlmToday:
    spent: Decimal
    unpriced: int
    budget: Decimal


@dataclass(frozen=True)
class AlertInputs:
    equity: Equity
    kill: KillState
    pid: int | None
    positions: Sequence[Row]  # baris `open_position_rows`
    reconciliation: Sequence[Json]
    market: Json
    llm: LlmToday
    pending_fees: dict[str, int]
    strategy_errors: int


def _alert(
    code: str, severity: str, message: str, venue: str | None = None, symbol: str | None = None
) -> Json:
    return {
        "code": code,
        "severity": severity,
        "message": safe_text(message),
        "venue": venue,
        "symbol": symbol,
    }


def _kill(kill: KillState) -> list[Json]:
    found: list[Json] = []
    if kill.global_mode is not None:
        found.append(
            _alert(
                "kill_switch_active",
                "critical",
                f"kill switch {kill.global_mode} is on for the whole profile",
            )
        )
    for venue, mode in sorted(kill.venues.items()):
        found.append(
            _alert(
                "kill_switch_active",
                "critical",
                f"kill switch {mode} is on for venue {venue}",
                venue,
            )
        )
    return found


def _positions(rows: Sequence[Row]) -> list[Json]:
    return [
        _alert(
            "unprotected_position",
            "critical",
            f"{r[1]} on {r[0]} has no stop price",
            str(r[0]),
            str(r[1]),
        )
        for r in rows
        if r[5] is None
    ]


def _fees(pending: dict[str, int]) -> list[Json]:
    return [
        _alert(
            "unbooked_tx_fee",
            "warning",
            f"{n} transaction fee(s) not booked yet on {venue}; opening orders there are"
            " refused (R5) until they are",
            venue,
        )
        for venue, n in sorted(pending.items())
    ]


def _recon(ctx: ProfileContext, rows: Sequence[Json], has_positions: bool) -> list[Json]:
    found: list[Json] = []
    max_age = ctx.config.risk.reconcile_kill_after_s
    for r in rows:
        venue = str(r["venue"])
        if r["status"] in {"mismatch", "error"}:
            found.append(
                _alert(
                    "reconciliation_mismatch",
                    "critical",
                    f"latest reconciliation of {venue} is {r['status']} ({r['diffs']} diffs)",
                    venue,
                )
            )
        age = r["age_s"]
        if isinstance(age, int) and age > max_age:
            found.append(
                _alert(
                    "reconciliation_stale",
                    "warning",
                    f"latest reconciliation of {venue} is {age}s old",
                    venue,
                )
            )
    if not rows and has_positions:
        found.append(
            _alert(
                "reconciliation_stale",
                "warning",
                "positions exist but no reconciliation was recorded",
            )
        )
    return found


def _staleness(inputs: AlertInputs, ctx: ProfileContext) -> list[Json]:
    found: list[Json] = []
    if inputs.pid is None:
        found.append(_alert("daemon_down", "warning", "taos run is not running for this profile"))
    elif inputs.equity.at is not None:
        age = age_s(inputs.equity.at, ctx.now) or 0
        if age > STALE_PNL.total_seconds():
            found.append(_alert("stale_pnl", "warning", f"latest PnL snapshot is {age}s old"))
    for quote in _quotes(inputs.market):
        age = quote.get("age_s")
        if isinstance(age, int) and age > ctx.config.risk.max_price_age_s:
            symbol = str(quote.get("symbol"))
            found.append(
                _alert("stale_quote", "warning", f"quote for {symbol} is {age}s old", None, symbol)
            )
    return found


def _quotes(market: Json) -> list[Json]:
    raw = market.get("quotes")
    return [q for q in raw if isinstance(q, dict)] if isinstance(raw, list) else []  # pyright: ignore[reportUnknownVariableType]


def _limits(inputs: AlertInputs, ctx: ProfileContext) -> list[Json]:
    found: list[Json] = []
    llm = inputs.llm
    if llm.spent >= llm.budget:
        found.append(
            _alert(
                "llm_budget_exhausted",
                "warning",
                "LLM budget for today is used up; agents are not woken",
            )
        )
    loss, limit = inputs.equity.loss_today_pct, ctx.config.risk.daily_loss_pct
    if loss is not None and limit > 0 and loss >= limit * NEAR_LIMIT:
        found.append(
            _alert(
                "daily_loss_near_limit",
                "warning",
                f"daily loss {loss:.2f}% is close to the {limit}% limit (R15)",
            )
        )
    if inputs.strategy_errors:
        found.append(
            _alert(
                "strategy_load_errors",
                "warning",
                f"{inputs.strategy_errors} strategy file(s) fail to load; run"
                " `taos strategy validate`",
            )
        )
    return found


def alerts(ctx: ProfileContext, inputs: AlertInputs) -> list[Json]:
    return [
        *_kill(inputs.kill),
        *_positions(inputs.positions),
        *_recon(ctx, inputs.reconciliation, bool(inputs.positions)),
        *_fees(inputs.pending_fees),
        *_staleness(inputs, ctx),
        *_limits(inputs, ctx),
    ]
