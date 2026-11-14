"""Bukti untuk LLM autopilot (A1 §2.2): HANYA angka dan field terstruktur milik TAOS.

Tidak pernah masuk: teks riset/RSS/kalender/browser, memori agen, playbook (body SKILL.md),
URL/topik sinyal `event`, kunci, dan deskripsi strategi buatan agen. Setiap nilai dilewatkan
daftar-putih: angka jadi teks desimal, enum dicocokkan pola, nama dicocokkan pola strategi.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

from taos.autopilot.overfit_gate import evidence_block, thresholds
from taos.autopilot.validator import Facts, StrategyView, dev_unlimited
from taos.config.schema import RiskConfig

MIN_EPISODES = 20
# Bukti uang sungguhan (H2): walk-forward atas versi PERSIS ini (spec_sha), selesai <= 30 hari.
EVIDENCE_MAX_AGE = timedelta(days=30)
STRONG = frozenset({"strong", "suggestive"})
_NAME = re.compile(r"^[a-z0-9_]{1,40}$")
_NUMBER = re.compile(r"^-?[0-9]{1,15}(\.[0-9]{1,12})?$")
_ENUM = re.compile(r"^[a-z_]{1,24}$")
_SIGNAL_TEXT = frozenset({"sources", "topic"})
RISK_FIELDS = ("max_order_pct", "max_risk_per_trade_pct", "daily_loss_pct", "max_drawdown_pct",
               "max_asset_exposure_pct", "max_gross_exposure_pct", "max_leverage")  # fmt: skip
SIG_KEYS = ("status", "episodes", "trades", "p_adjusted", "observed_pct", "random_median_pct")
SUMMARY_KEYS = ("net_return_pct", "max_drawdown_pct", "sharpe", "trades", "win_rate_pct",
                "significance_status", "p_adjusted", "signals", "rejected", "overfit_trades",
                "dsr_probability", "mc_p95_drawdown_pct", "mc_prob_loss_pct")  # fmt: skip
MAX_DESCRIPTION = 300


@dataclass(frozen=True)
class Proof:
    """Satu walk-forward selesai: versi yang diuji (`result.trial.spec_sha`) dan signifikansinya."""

    spec_sha: str | None
    finished_at: datetime | None
    significance: Mapping[str, object] | None


@dataclass(frozen=True)
class StrategyData:
    """Fakta per strategi yang sudah dibaca (journal, Q1 live, backtest terakhir)."""

    journal: Mapping[str, object]
    live: Mapping[str, object] | None
    backtests: Mapping[str, object]
    proofs: tuple[Proof, ...] = ()


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _scalar(value: object) -> object:
    """Angka -> teks desimal; bool/None apa adanya; teks hanya enum/angka pendek; lainnya None."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, str) and (_NUMBER.fullmatch(value) or _ENUM.fullmatch(value)):
        return value
    return None


def numbers(data: Mapping[str, object], keys: Sequence[str] | None = None) -> dict[str, object]:
    picked = keys if keys is not None else tuple(data)
    out: dict[str, object] = {}
    for key in picked:
        if not _NAME.fullmatch(key) or key not in data:
            continue
        value = _scalar(data[key])
        if value is not None or data[key] is None:
            out[key] = value
    return out


def structured_spec(view: StrategyView) -> dict[str, object]:
    spec = view.spec
    dumped = spec.model_dump(mode="python")
    signals = [
        numbers({k: v for k, v in cast("dict[str, object]", s).items() if k not in _SIGNAL_TEXT})
        for s in cast("list[object]", dumped["signals"])
        if isinstance(s, dict)
    ]
    out: dict[str, object] = {
        "name": spec.name, "status": spec.status, "created_by": spec.created_by,
        "decision_mode": spec.decision_mode, "timeframe": spec.timeframe,
        "symbols": list(spec.symbols), "venues": list(spec.venues), "sides": spec.sides,
        "leverage": None if spec.leverage is None else format(spec.leverage, "f"),
        "signals": signals, "stop": numbers(cast("dict[str, object]", dumped["stop"])),
        "sizing": numbers(cast("dict[str, object]", dumped["sizing"])),
        "risk_overrides": numbers(cast("dict[str, object]", dumped["risk_overrides"])),
        "sha256": view.sha256,
    }  # fmt: skip
    if spec.created_by == "operator":  # teks buatan agen tidak pernah masuk prompt (A1 §2.2)
        out["description"] = _plain(spec.description)
    return out


def _plain(text: str) -> str:
    return "".join(c for c in text if c.isprintable())[:MAX_DESCRIPTION]


def significance_block(found: Mapping[str, object] | None) -> dict[str, object] | None:
    if found is None:
        return None
    out: dict[str, object] = {}
    for window in ("all", "recent"):
        block = found.get(window)
        out[window] = (numbers(cast("dict[str, object]", block), SIG_KEYS)
                       if isinstance(block, dict) else None)  # fmt: skip
    trials = found.get("trials")
    out["trials"] = trials if isinstance(trials, int) and not isinstance(trials, bool) else None
    return out


def strong(block: object) -> bool:
    """Status strong/suggestive dengan episodes >= 20 (pagar aktivasi uang sungguhan)."""
    if not isinstance(block, dict):
        return False
    data = cast("dict[str, object]", block)
    episodes = data.get("episodes")
    return (data.get("status") in STRONG and isinstance(episodes, int)
            and not isinstance(episodes, bool) and episodes >= MIN_EPISODES)  # fmt: skip


def evidence_ok(data: StrategyData, sha256: str, now: datetime) -> bool:
    """Pagar aktivasi uang sungguhan: walk-forward strong/suggestive (>= 20 episode) atas teks
    yang PERSIS akan diaktifkan, selesai <= 30 hari lalu. Tune apa pun mengubah sha = bukti lama
    gugur. Signifikansi live Q1 TIDAK dihitung: trade live tidak bisa diikat ke satu versi
    strategi (journal tidak menyimpan sha versi), jadi fail-closed."""
    return any(
        p.spec_sha == sha256 and p.finished_at is not None
        and timedelta(0) <= now - p.finished_at <= EVIDENCE_MAX_AGE and strong(p.significance)
        for p in data.proofs
    )  # fmt: skip


def risk_block(risk: RiskConfig) -> dict[str, object]:
    return {name: format(getattr(risk, name), "f") for name in RISK_FIELDS}


def build_evidence(
    facts: Facts,
    risk: RiskConfig,
    data: Mapping[str, StrategyData],
    previous: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    config = facts.config
    strategies: list[dict[str, object]] = []
    for name in sorted(facts.strategies):
        item = structured_spec(facts.strategies[name])
        found = data.get(name)
        if found is not None:
            item["journal"] = dict(found.journal)
            item["live_significance"] = significance_block(found.live)
            item["backtests"] = dict(found.backtests)
        item["overfit_check"] = evidence_block(
            facts.overfit.get(name), blocking=facts.real_money, now=facts.now,
            min_fee_bps=facts.min_fee_bps, min_slippage_bps=facts.min_slippage_bps,
        )  # fmt: skip
        last = facts.last_change.get(name)
        item["last_change_at"] = None if last is None else iso(last)
        strategies.append(item)
    return {
        "now": iso(facts.now),
        "profile": {"mode": facts.mode, "real_money": facts.real_money, "venue": facts.venue,
                    "allowlist": list(facts.allowlist)},
        "risk_limits_read_only": risk_block(risk),
        "autopilot": {
            "max_active": config.max_active, "cooldown_hours": config.cooldown_hours,
            "actions_left_today": _left(facts, config.max_actions_per_day, facts.actions_used),
            "backtests_left_today": _left(facts, config.max_backtests_per_day,
                                          facts.backtests_used),
            "dev_mode": dev_unlimited(facts),
            "backtest_slot_free": not facts.backtest_busy,
            "backtest_available": facts.backtest_available,
            "overfit_gate_read_only": thresholds(),
        },
        "strategies": strategies,
        "previous_decisions": [previous_row(d, frozenset(facts.strategies)) for d in previous],
    }  # fmt: skip


def _left(facts: Facts, limit: int, used: int) -> int | None:
    """None = tanpa batas harian (dev_mode)."""
    return None if dev_unlimited(facts) else max(limit - used, 0)


ACTIONS = frozenset({"activate", "pause", "tune", "backtest", "hold", "skip", "halt", "off",
                     "invalid_output", "restart"})  # fmt: skip
VERDICTS = frozenset({"applied", "rejected", "skipped", "failed"})
# Kode `detail` yang boleh masuk prompt (teks sebelum ':'); lainnya `other` (M2).
CODES = frozenset({
    "unknown_action", "forbidden_field", "bad_reason", "unknown_strategy", "pinned",
    "operator_veto", "cooldown", "quota", "not_active", "bad_status", "max_active",
    "agent_strategy_paper_only", "no_evidence", "not_allowlisted", "bad_params", "invalid_spec",
    "unknown_path", "not_numeric", "sizing_up", "stop_up", "no_change", "change_too_large",
    "below_floor", "outside_baseline", "bad_mode", "bad_days", "backtest_quota", "bad_grid",
    "insufficient_trades", "overfit_unchecked", "overfit_dsr_low", "overfit_drawdown_high",
    "overfit_stale", "overfit_costs_low",
    "backtest_failed_recently", "backtest_unavailable", "one_backtest_per_cycle",
    "backtest_slot_busy", "hold", "changed_since_review", "health_changed", "cycle_error",
    "pending_fees",
    "equity_unknown", "llm_budget", "llm_error", "health_unknown", "kill_switch",
    "reconciliation", "daily_loss", "drawdown", "cooldown_restart", "autopilot_off",
    "strategy-activate", "strategy-pause", "strategy-save", "backtest", "daemon-restart",
})  # fmt: skip
_TS = re.compile(r"^[0-9T:.+Z-]{10,40}$")


def previous_row(decision: Mapping[str, object], known: frozenset[str]) -> dict[str, object]:
    """Keputusan sebelumnya tanpa teks bebas: nama strategi hanya bila dikenal, `detail` hanya
    kode daftar-putih (M2). Baris lama bisa memuat apa pun yang pernah ditulis model."""
    params = decision.get("params")
    strategy, action, verdict = (decision.get(k) for k in ("strategy", "action", "verdict"))
    at = decision.get("at")
    return {
        "at": at if isinstance(at, str) and _TS.fullmatch(at) else None,
        "action": action if action in ACTIONS else "other",
        "strategy": strategy if isinstance(strategy, str) and strategy in known else None,
        "verdict": verdict if verdict in VERDICTS else "other",
        "params": _flat(cast("dict[str, object]", params)) if isinstance(params, dict) else None,
        "detail": _code(decision.get("detail")),
    }  # fmt: skip


def _code(detail: object) -> str | None:
    if not isinstance(detail, str):
        return None
    head = detail.split(":", 1)[0].strip()
    return head if head in CODES else "other"


_PATH = re.compile(r"^[a-z0-9_.]{1,64}$")
_GRID = re.compile(r"^[a-z0-9_.]{1,64}=[0-9.,-]{1,100}$")


def _flat(params: Mapping[str, object]) -> dict[str, object]:
    """Parameter keputusan lama (satu tingkat `params` untuk tune) tanpa teks bebas."""
    out: dict[str, object] = {}
    for key, item in params.items():
        value: object = item
        if isinstance(value, dict):
            out.update(_flat(cast("dict[str, object]", value)))
        elif isinstance(value, list):
            items = cast("list[object]", value)
            if _PATH.fullmatch(key):
                out[key] = [v for v in items if isinstance(v, str) and _GRID.fullmatch(v)]
        elif _PATH.fullmatch(key) and (scalar := _scalar(value)) is not None:
            out[key] = scalar
    return out
