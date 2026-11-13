"""Bukti untuk LLM autopilot (A1 §2.2): HANYA angka dan field terstruktur milik TAOS.

Tidak pernah masuk: teks riset/RSS/kalender/browser, memori agen, playbook (body SKILL.md),
URL/topik sinyal `event`, kunci, dan deskripsi strategi buatan agen. Setiap nilai dilewatkan
daftar-putih: angka jadi teks desimal, enum dicocokkan pola, nama dicocokkan pola strategi.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

from taos.autopilot.validator import Facts, StrategyView
from taos.config.schema import RiskConfig

MIN_EPISODES = 20
STRONG = frozenset({"strong", "suggestive"})
_NAME = re.compile(r"^[a-z0-9_]{1,40}$")
_NUMBER = re.compile(r"^-?[0-9]{1,15}(\.[0-9]{1,12})?$")
_ENUM = re.compile(r"^[a-z_]{1,24}$")
_SIGNAL_TEXT = frozenset({"sources", "topic"})
RISK_FIELDS = ("max_order_pct", "max_risk_per_trade_pct", "daily_loss_pct", "max_drawdown_pct",
               "max_asset_exposure_pct", "max_gross_exposure_pct", "max_leverage")  # fmt: skip
SIG_KEYS = ("status", "episodes", "trades", "p_adjusted", "observed_pct", "random_median_pct")
SUMMARY_KEYS = ("net_return_pct", "max_drawdown_pct", "sharpe", "trades", "win_rate_pct",
                "significance_status", "p_adjusted")  # fmt: skip
MAX_DESCRIPTION = 300


@dataclass(frozen=True)
class StrategyData:
    """Fakta per strategi yang sudah dibaca (journal, Q1 live, backtest terakhir)."""

    journal: Mapping[str, object]
    live: Mapping[str, object] | None
    backtests: Mapping[str, object]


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


def evidence_ok(data: StrategyData) -> bool:
    live = data.live or {}
    walk = data.backtests.get("walkforward")
    found = cast("dict[str, object]", walk) if isinstance(walk, dict) else {}
    walk_sig = found.get("significance")
    return strong(live.get("all")) or strong(live.get("recent")) or strong(walk_sig)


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
            "actions_left_today": max(config.max_actions_per_day - facts.actions_used, 0),
            "backtests_left_today": max(config.max_backtests_per_day - facts.backtests_used, 0),
        },
        "strategies": strategies,
        "previous_decisions": [_previous(d) for d in previous],
    }  # fmt: skip


def _previous(decision: Mapping[str, object]) -> dict[str, object]:
    """Keputusan sebelumnya tanpa teks alasan bebas (hanya aksi, hasil, kode)."""
    params = decision.get("params")
    detail = decision.get("detail")
    return {
        "at": decision.get("at"), "action": decision.get("action"),
        "strategy": decision.get("strategy"), "verdict": decision.get("verdict"),
        "params": _flat(cast("dict[str, object]", params)) if isinstance(params, dict) else None,
        "detail": _plain(detail)[:160] if isinstance(detail, str) else None,
    }  # fmt: skip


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
