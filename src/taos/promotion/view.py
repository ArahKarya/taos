"""JSON `GET .../promotion` (U5, B63): checklist, perbandingan, evaluasi, stage. Uang = string."""

from datetime import UTC, datetime
from decimal import Decimal

from taos.eval.compare import Comparison
from taos.eval.metrics import Metrics
from taos.promote_eval import Evaluation, StrategyEval
from taos.promotion.checklist import DELAYED_TARGETS, Checklist
from taos.promotion.journal import Stage

COOL_OFF_S = 15 * 60
COMMIT_WINDOW_S = 60 * 60
UNAVAILABLE_GUIDANCE = (
    "start taos run to evaluate the checklist, or use taos profile promote from a shell"
)


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _num(value: Decimal | None) -> str | None:
    return None if value is None else format(value.normalize(), "f")


def checklist_json(checklist: Checklist, stage: Stage | None, now: datetime) -> dict[str, object]:
    result = checklist.promotion
    running = checklist.running_mode
    return {
        "evaluated": True, "reason": None, "profile": checklist.profile,
        "current_mode": checklist.current_mode, "running_mode": running,
        "restart_required": running is not None and running != checklist.current_mode,
        "next": _next(checklist), "demote": list(checklist.demotions),
        "checklist": [i.json() for i in checklist.items],
        "comparison": _comparison(result.comparison, checklist.paper_profile),
        "evaluation": _evaluation(result.evaluation),
        "warnings": list(checklist.warnings), "guidance": result.guidance,
        "stage": stage_json(stage, now), "evaluated_at": iso(checklist.evaluated_at),
    }  # fmt: skip


def unavailable_json(profile: str, reason: str, current_mode: str | None) -> dict[str, object]:
    return {
        "evaluated": False, "reason": reason, "profile": profile, "current_mode": current_mode,
        "running_mode": None, "restart_required": False, "next": None, "demote": [],
        "checklist": [], "comparison": None, "evaluation": None, "warnings": [],
        "guidance": UNAVAILABLE_GUIDANCE, "stage": None, "evaluated_at": None,
    }  # fmt: skip


def _next(checklist: Checklist) -> dict[str, object] | None:
    target = checklist.target
    if target is None:
        return None
    delayed = target in DELAYED_TARGETS and checklist.applies_here
    return {
        "mode": target, "applies_here": checklist.applies_here, "ready": checklist.ready,
        "delayed": delayed, "delay_s": COOL_OFF_S if delayed else 0,
        "commit_window_s": COMMIT_WINDOW_S if delayed else 0,
        "confirm": ["profile", "mode"], "blocked_by": list(checklist.blocked_by),
    }  # fmt: skip


def stage_json(stage: Stage | None, now: datetime) -> dict[str, object] | None:
    if stage is None or not stage.is_open(now):
        return None
    state = stage.state(now)
    until = stage.not_before if state == "cooling_off" else stage.expires_at
    return {
        "id": stage.id, "from_mode": stage.from_mode, "to_mode": stage.to_mode,
        "staged_by": stage.staged_by, "created_at": iso(stage.created_at),
        "not_before": iso(stage.not_before), "expires_at": iso(stage.expires_at),
        "state": state, "remaining_s": max(0, int((until - now).total_seconds())),
    }  # fmt: skip


def _comparison(found: Comparison | None, paper: str | None) -> dict[str, object] | None:
    if found is None:
        return None
    pct = found.agreement_pct
    return {
        "paper_profile": paper, "matched": found.matched, "agree": found.agree,
        "agreement_pct": None if pct is None else _num(pct.quantize(Decimal("0.1"))),
        "disagreements": len(found.disagreements), "only_profile": len(found.only_a),
        "only_paper": len(found.only_b),
    }  # fmt: skip


def _metrics(metrics: Metrics) -> dict[str, object]:
    return {
        "net_return_pct": _num(metrics.net_return_pct),
        "max_drawdown_pct": _num(metrics.max_drawdown_pct), "sharpe": _num(metrics.sharpe),
        "expectancy": _num(metrics.expectancy), "win_rate_pct": _num(metrics.win_rate_pct),
        "trades": metrics.trades, "llm_cost": _num(metrics.llm_cost),
    }  # fmt: skip


def _strategy(line: StrategyEval) -> dict[str, object]:
    return {
        "name": line.name, "decision_mode": line.decision_mode, **_metrics(line.report.metrics),
        "buy_and_hold_pct": _num(line.report.buy_and_hold_pct),
        "script": None if line.script is None else _metrics(line.script),
        "script_note": line.script_note, "warning": line.warning,
        # Q1 (B64): edge vs entry acak, hanya informasi (tidak memengaruhi `ready`).
        "significance": None if line.significance is None else line.significance.to_dict(),
        "significance_warning": line.significance_warning,
    }  # fmt: skip


def _evaluation(found: Evaluation | None) -> dict[str, object] | None:
    if found is None:
        return None
    return {
        "since": iso(found.since), "until": iso(found.until), "baselines": found.baselines,
        "notes": list(found.notes), "strategies": [_strategy(s) for s in found.strategies],
    }  # fmt: skip
