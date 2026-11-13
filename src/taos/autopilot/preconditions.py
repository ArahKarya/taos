"""Pra-syarat siklus (A1 §2.1). Gagal kesehatan = autopilot MATI (`halted`); selain itu dilewati.

Kesehatan (halt): kill switch aktif, rekonsiliasi venue tidak ok/dust_only (atau basi / belum
pernah), rugi hari ini >= `stop_on_daily_loss_pct`, drawdown >= `stop_on_drawdown_pct`.
Lewati (skip): fee transaksi tertunda, ekuitas tidak bisa dinilai (fail-closed), budget LLM habis.
Fakta dikumpulkan perakitan daemon (`taos.autopilot_wiring`); modul ini hanya memutuskan.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from taos.config.autopilot_schema import AutopilotConfig

HEALTHY_RECONCILIATION = frozenset({"ok", "dust_only"})


@dataclass(frozen=True)
class Health:
    kill_scopes: tuple[str, ...]
    # (venue, status) per venue live; status None = belum pernah, "stale" = terlalu lama.
    reconciliation: tuple[tuple[str, str | None], ...]
    pending_fees: int
    daily_loss_pct: Decimal | None
    drawdown_pct: Decimal | None
    budget_reason: str | None


@dataclass(frozen=True)
class Gate:
    kind: Literal["ok", "skip", "halt"]
    code: str
    detail: str


OK = Gate("ok", "ok", "")


def check(health: Health, config: AutopilotConfig) -> Gate:
    return _halt(health, config) or _skip(health) or OK


def _halt(health: Health, config: AutopilotConfig) -> Gate | None:
    if health.kill_scopes:
        return Gate("halt", "kill_switch", f"kill switch active: {', '.join(health.kill_scopes)}")
    bad = [f"{v}: {s or 'never'}" for v, s in health.reconciliation
           if s not in HEALTHY_RECONCILIATION]  # fmt: skip
    if bad:
        return Gate("halt", "reconciliation", f"reconciliation not healthy ({'; '.join(bad)})")
    loss, limit = health.daily_loss_pct, config.stop_on_daily_loss_pct
    if loss is not None and loss >= limit:
        return Gate("halt", "daily_loss", f"daily loss {_pct(loss)}% >= {_pct(limit)}%")
    drawdown, cap = health.drawdown_pct, config.stop_on_drawdown_pct
    if drawdown is not None and drawdown >= cap:
        return Gate("halt", "drawdown", f"drawdown {_pct(drawdown)}% >= {_pct(cap)}%")
    return None


def urgent(health: Health) -> str | None:
    """Pemeriksaan murah sebelum SETIAP eksekusi (review A1): kill switch/panic, rekonsiliasi."""
    if health.kill_scopes:
        return f"kill switch active: {', '.join(health.kill_scopes)}"
    bad = [f"{v}: {s or 'never'}" for v, s in health.reconciliation
           if s not in HEALTHY_RECONCILIATION]  # fmt: skip
    return f"reconciliation not healthy ({'; '.join(bad)})" if bad else None


def _skip(health: Health) -> Gate | None:
    if health.pending_fees:
        return Gate("skip", "pending_fees", f"{health.pending_fees} transaction fee(s) unbooked")
    if health.daily_loss_pct is None or health.drawdown_pct is None:
        return Gate("skip", "equity_unknown", "daily loss / drawdown cannot be measured")
    if health.budget_reason is not None:
        return Gate("skip", "llm_budget", health.budget_reason)
    return None


def _pct(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")
