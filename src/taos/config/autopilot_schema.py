"""Blok `autopilot:` (A1, B66): LLM mengelola strategi di dalam pagar kode. Mati secara default.

Batas berhenti autopilot harus DI BAWAH batas Risk Engine (`risk.daily_loss_pct`,
`risk.max_drawdown_pct`): autopilot mati lebih dulu, kill switch tetap pagar terakhir. Diperiksa
hanya bila `enabled: true`, sehingga profil lama dengan batas risk ketat tetap termuat.
"""

from decimal import Decimal
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from taos.config.issues import ConfigIssue

if TYPE_CHECKING:
    from taos.config.schema import TaosConfig


def _reject_float(value: object) -> object:
    if isinstance(value, float):
        raise ValueError("float is not allowed for percentages; write it as a number in YAML")
    return value


Pct = Annotated[Decimal, BeforeValidator(_reject_float)]
# Siklus lebih rapat dari MIN_INTERVAL hanya untuk pengembangan (dev_mode, bukan uang sungguhan).
MIN_INTERVAL = 60
DEV_MIN_INTERVAL = 5
LIVE_MODES = frozenset({"live", "live_micro"})


class AutopilotConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = Field(
        default=False, description="BERBAHAYA: LLM boleh mengaktifkan/menjeda/menyetel strategi"
    )
    interval_minutes: int = Field(
        default=360, strict=True, ge=DEV_MIN_INTERVAL, le=1440,
        description="jarak antar siklus keputusan (di bawah 60 hanya dengan dev_mode)",
    )  # fmt: skip
    max_active: int = Field(
        default=3, strict=True, ge=1, le=5, description="strategi aktif maks yang dikelola"
    )
    max_actions_per_day: int = Field(
        default=5, strict=True, ge=1, le=20, description="aksi pengubah maks per hari (WIB)"
    )
    max_backtests_per_day: int = Field(
        default=6, strict=True, ge=0, le=20, description="backtest maks per hari (WIB)"
    )
    cooldown_hours: int = Field(
        default=24, strict=True, ge=1, le=168, description="jeda per strategi antar aksi pengubah"
    )
    stop_on_daily_loss_pct: Pct = Field(
        default=Decimal(2), gt=0, le=100,
        description="autopilot mati bila rugi hari ini >= ini (% ekuitas)",
    )  # fmt: skip
    stop_on_drawdown_pct: Pct = Field(
        default=Decimal(6), gt=0, le=100,
        description="autopilot mati bila drawdown >= ini (% ekuitas puncak)",
    )  # fmt: skip
    dev_mode: bool = Field(
        default=False,
        description="pengembangan: tanpa kuota harian, cooldown, dan jeda run-now; ditolak di"
        " profil uang sungguhan",
    )


def check_autopilot(config: "TaosConfig") -> list[ConfigIssue]:
    """Batas berhenti autopilot < batas risk yang sepadan (A1 §1). Pagar dev_mode/interval
    berlaku SELALU, juga saat autopilot mati (review H: berkas mati + dev_mode di uang
    sungguhan dulu termuat)."""
    autopilot = config.autopilot
    issues = _dev_issues(config)
    if not autopilot.enabled:
        return issues
    pairs = (
        ("stop_on_daily_loss_pct", autopilot.stop_on_daily_loss_pct, "daily_loss_pct",
         config.risk.daily_loss_pct),
        ("stop_on_drawdown_pct", autopilot.stop_on_drawdown_pct, "max_drawdown_pct",
         config.risk.max_drawdown_pct),
    )  # fmt: skip
    for name, value, risk_name, limit in pairs:
        if value >= limit:
            issues.append(ConfigIssue(
                f"autopilot.{name}",
                f"must be below risk.{risk_name} ({limit}); got {value}",
            ))  # fmt: skip
    return issues


def real_money(config: "TaosConfig") -> bool:
    """live/live_micro di venue trading yang BUKAN testnet (sama dengan autopilot.gather)."""
    from taos.config.schema import trading_venue  # noqa: PLC0415 - schema mengimpor modul ini

    if config.mode not in LIVE_MODES:
        return False
    venue = trading_venue(config)
    return venue is None or not venue[1].testnet


def _dev_issues(config: "TaosConfig") -> list[ConfigIssue]:
    autopilot = config.autopilot
    issues: list[ConfigIssue] = []
    if autopilot.dev_mode and real_money(config):
        reason = "not allowed on a real-money profile (testnet/paper only)"
        issues.append(ConfigIssue("autopilot.dev_mode", reason))
    if autopilot.interval_minutes < MIN_INTERVAL and not autopilot.dev_mode:
        reason = f"below {MIN_INTERVAL} needs autopilot.dev_mode"
        issues.append(ConfigIssue("autopilot.interval_minutes", reason))
    return issues
