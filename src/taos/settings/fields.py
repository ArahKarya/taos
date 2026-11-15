"""Model setelan yang boleh diubah operator dari web (U4a, B61).

Daftar ini kurasi tetap: path di luar daftar = CLI saja. Arah (`direction`) menentukan apakah
perubahan melonggarkan risiko; `limit_kind` menentukan apakah pelonggaran ditunda di live.
Deskripsi, default, dan batas diambil dari skema Pydantic yang sama dengan CLI/daemon.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, cast

from annotated_types import Ge, Gt, Le, Lt
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from taos.config.schema import TaosConfig

Kind = Literal["decimal", "int", "bool", "enum", "time", "symbols"]
# `order_loosens`: pilihan `choices` yang lebih belakang = lebih longgar (review L1: notify_level).
# `true_loosens`: menyalakan = melonggarkan (A1/B66: `autopilot.enabled`).
Direction = Literal["higher_loosens", "lower_loosens", "false_loosens", "true_loosens",
                    "add_loosens", "order_loosens", "neutral"]  # fmt: skip
LimitKind = Literal["risk", "budget", "monitoring", "none"]
ALLOWLIST_PREFIX = "risk.allowlist."
VENUE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
SYMBOL = re.compile(r"[A-Z0-9]{1,20}/[A-Z0-9]{1,20}(:[A-Z0-9]{1,20})?")
MAX_SYMBOLS = 50
# Delay pelonggaran di live/live_micro: konstanta kode, bukan field config (field = celah).
LOOSEN_DELAY_S = 1800
DELAY_MODES = frozenset({"live", "live_micro"})
CLI_ONLY = (
    "mode", "base_currency", "venues", "signer", "dashboard", "webhook", "scheduler",
    "marketdata", "datahub", "research", "memory", "heartbeat", "llm.provider", "llm.model",
    "llm.base_url", "llm.pricing", "llm.fallback", "llm.aux", "llm.live_budget_usd",
    "gateway.telegram.allowed_user_ids", "gateway.telegram.toolsets", "gateway.telegram.base_url",
    "agent.toolsets",
)  # fmt: skip


@dataclass(frozen=True)
class FieldSpec:
    path: str
    section: str
    label: str
    kind: Kind
    unit: str | None
    direction: Direction
    limit_kind: LimitKind
    min: Decimal | None = None
    max: Decimal | None = None
    choices: tuple[str, ...] | None = None


SECTIONS = (
    ("capital", "Capital"), ("risk", "Risk limits"), ("allowlist", "Allowlist"),
    ("budget", "LLM budget"), ("agent", "Agent"), ("notifications", "Notifications"),
    ("pipeline", "Pipeline board"), ("shutdown", "Shutdown"), ("autopilot", "Autopilot"),
)  # fmt: skip
_PCT = (Decimal(0), Decimal(100))


def _f(  # noqa: PLR0913, PLR0917 - tabel deklaratif di bawah
    path: str, section: str, label: str, kind: Kind, unit: str | None, direction: Direction,
       limit: LimitKind = "risk", bounds: tuple[Decimal | None, Decimal | None] = (None, None),
       choices: tuple[str, ...] | None = None) -> FieldSpec:  # fmt: skip
    return FieldSpec(path, section, label, kind, unit, direction, limit, bounds[0], bounds[1],
                     choices)  # fmt: skip


_R = "risk"
_AP = "autopilot"
_HL: Direction = "higher_loosens"
FIELDS: tuple[FieldSpec, ...] = (
    _f("equity_allocation", "capital", "Equity allocation", "decimal", "quote", _HL),
    _f("risk.max_order_pct", _R, "Max order size", "decimal", "pct", _HL, bounds=_PCT),
    _f("risk.max_micro_order_usd", _R, "Max live_micro order", "decimal", "usd", _HL),
    _f("risk.max_asset_exposure_pct", _R, "Max exposure per asset", "decimal", "pct", _HL,
       bounds=_PCT),
    _f("risk.max_gross_exposure_pct", _R, "Max gross exposure", "decimal", "pct", _HL, bounds=_PCT),
    _f("risk.max_gross_exposure_perp_pct", _R, "Max gross perp exposure", "decimal", "pct", _HL),
    _f("risk.max_leverage", _R, "Max leverage", "decimal", "x", _HL, bounds=(Decimal(1), None)),
    _f("risk.liquidation_atr_mult", _R, "Min liquidation distance", "decimal", "x_atr",
       "lower_loosens"),
    _f("risk.max_risk_per_trade_pct", _R, "Max loss per trade", "decimal", "pct", _HL, bounds=_PCT),
    _f("risk.daily_loss_pct", _R, "Daily loss limit", "decimal", "pct", _HL, bounds=_PCT),
    _f("risk.max_drawdown_pct", _R, "Max drawdown", "decimal", "pct", _HL, bounds=_PCT),
    _f("risk.micro_asset_exposure_pct", _R, "live_micro exposure per asset", "decimal", "pct", _HL,
       bounds=_PCT),
    _f("risk.max_price_deviation_pct", _R, "Max price deviation", "decimal", "pct", _HL,
       bounds=_PCT),
    _f("risk.max_book_share_pct", _R, "Max book share", "decimal", "pct", _HL, bounds=_PCT),
    _f("risk.emergency_slippage_pct", _R, "Emergency slippage", "decimal", "pct", _HL, bounds=_PCT),
    _f("risk.min_stop_atr_mult", _R, "Min stop distance", "decimal", "x_atr", "lower_loosens"),
    _f("risk.require_stop_loss", _R, "Stop loss required", "bool", None, "false_loosens"),
    _f("risk.max_price_age_s", _R, "Max price age", "int", "s", _HL),
    _f("risk.stop_attach_timeout_s", _R, "Stop attach timeout", "int", "s", _HL),
    _f("risk.reconcile_kill_after_s", _R, "Reconcile kill after", "int", "s", _HL),
    _f("risk.max_clock_drift_s", _R, "Max clock drift", "int", "s", _HL),
    _f("risk.max_orders_per_minute", _R, "Max orders per minute", "int", "per_min", _HL),
    _f("risk.max_orders_per_day", _R, "Max orders per day", "int", "per_day", _HL),
    _f("risk.transient_cooldown_s", _R, "Cooldown after transient reject", "int", "s",
       "lower_loosens"),
    _f("llm.research_budget_usd", "budget", "Daily LLM budget", "decimal", "usd_per_day", _HL,
       "budget"),
    _f("llm.cost_ratio_monthly", "budget", "Live LLM cost ratio", "decimal", "pct", _HL, "budget",
       bounds=_PCT),
    _f("pipeline.live_budget_share", "budget", "Board share of LLM budget", "decimal", "share", _HL,
       "budget"),
    _f("agent.max_iterations", "agent", "Max iterations per turn", "int", "count", "neutral",
       "none"),
    _f("agent.max_output_tokens", "agent", "Max output tokens", "int", "tokens", "neutral", "none"),
    # Review L1: notifikasi lebih sedikit = pemantauan lebih longgar (ditunda di live). Urutan
    # `choices` = dari paling ketat ke paling longgar. `daily_summary_at` tetap netral: skema
    # mewajibkan jam HH:MM, jadi ringkasan harian tidak bisa dimatikan dari setelan ini.
    _f("gateway.telegram.notify_level", "notifications", "Notify level", "enum", None,
       "order_loosens", "monitoring", choices=("all", "trades", "errors", "none")),
    _f("gateway.telegram.daily_summary_at", "notifications", "Daily summary at (WIB)", "time", None,
       "neutral", "none"),
    _f("pipeline.enabled", "pipeline", "Board workers on", "bool", None, "neutral", "none"),
    _f("pipeline.workers", "pipeline", "Board workers", "int", "count", "neutral", "none"),
    _f("shutdown.cancel_open_entries", "shutdown", "Cancel entries at shutdown", "bool", None,
       "false_loosens"),
    # A1 (B66): BERBAHAYA. Menyalakan, lebih sering, lebih banyak = melonggarkan (ditunda di live).
    _f("autopilot.enabled", _AP, "Autopilot on (DANGEROUS)", "bool", None, "true_loosens"),
    _f("autopilot.interval_minutes", _AP, "Autopilot cycle every", "int", "min", "lower_loosens"),
    _f("autopilot.max_active", _AP, "Autopilot max active strategies", "int", "count", _HL),
    _f("autopilot.max_actions_per_day", _AP, "Autopilot actions per day", "int", "per_day", _HL),
    _f("autopilot.max_backtests_per_day", _AP, "Autopilot backtests per day", "int", "per_day",
       _HL),
    _f("autopilot.cooldown_hours", _AP, "Autopilot cooldown per strategy", "int", "h",
       "lower_loosens"),
    _f("autopilot.stop_on_daily_loss_pct", _AP, "Autopilot stops at daily loss", "decimal", "pct",
       _HL, bounds=_PCT),
    _f("autopilot.stop_on_drawdown_pct", _AP, "Autopilot stops at drawdown", "decimal", "pct", _HL,
       bounds=_PCT),
    _f("autopilot.dev_mode", _AP, "Autopilot dev mode (no quotas)", "bool", None, "true_loosens"),
)  # fmt: skip
BY_PATH: dict[str, FieldSpec] = {f.path: f for f in FIELDS}


def allowlist_spec(venue: str) -> FieldSpec:
    return FieldSpec(f"{ALLOWLIST_PREFIX}{venue}", "allowlist", f"Allowlist {venue}", "symbols",
                     None, "add_loosens", "risk")  # fmt: skip


def spec_for(path: str) -> FieldSpec | None:
    """Field yang boleh diubah, atau None (= CLI saja)."""
    if path.startswith(ALLOWLIST_PREFIX):
        venue = path.removeprefix(ALLOWLIST_PREFIX)
        return allowlist_spec(venue) if VENUE_NAME.fullmatch(venue) else None
    return BY_PATH.get(path)


def schema_field(path: str) -> FieldInfo:
    """FieldInfo Pydantic untuk path (allowlist: field `risk.allowlist`)."""
    parts = ["risk", "allowlist"] if path.startswith(ALLOWLIST_PREFIX) else path.split(".")
    model: type[BaseModel] = TaosConfig
    info: FieldInfo | None = None
    for part in parts:
        info = model.model_fields[part]
        annotation = info.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            model = annotation
    if info is None:
        raise KeyError(path)
    return info


def bounds(spec: FieldSpec) -> tuple[Decimal | None, Decimal | None]:
    """Batas kontrak, dipersempit oleh batas skema (gt/ge/le/lt)."""
    low, high = spec.min, spec.max
    for item in schema_field(spec.path).metadata:
        if isinstance(item, (Gt, Ge)):
            value = Decimal(str(cast("Any", item).gt if isinstance(item, Gt) else item.ge))
            low = value if low is None or value > low else low
        if isinstance(item, (Lt, Le)):
            value = Decimal(str(cast("Any", item).lt if isinstance(item, Lt) else item.le))
            high = value if high is None or value < high else high
    return low, high


def current_value(config: TaosConfig, spec: FieldSpec) -> object:
    """Nilai efektif (default terisi) dari config yang sudah divalidasi."""
    if spec.kind == "symbols":
        return list(config.risk.allowlist.get(spec.path.removeprefix(ALLOWLIST_PREFIX), ()))
    value: object = config
    for part in spec.path.split("."):
        value = getattr(value, part)
    return value


def default_value(spec: FieldSpec) -> object:
    if spec.kind == "symbols":
        return None
    return schema_field(spec.path).get_default(call_default_factory=True)


def venue_specs(config: TaosConfig) -> tuple[FieldSpec, ...]:
    return tuple(allowlist_spec(name) for name in sorted(config.venues))
