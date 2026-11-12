"""Bagian otomasi `config.yaml`: scheduler + monitor (F4-5, FR-SCH-03) dan webhook masuk (B54)."""

import ipaddress
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from taos.config.net import HostName, trusted_plain_host

_FROZEN = ConfigDict(frozen=True, extra="forbid")


def _reject_float(value: object) -> object:
    if isinstance(value, float):
        raise ValueError("float is not allowed for financial values; write it as a number in YAML")
    return value


Money = Annotated[Decimal, BeforeValidator(_reject_float)]


class MonitorConfig(BaseModel):
    """Mode monitor (FR-SCH-03): skrip murah, agent dibangunkan hanya di atas ambang.

    Event on-chain tidak termasuk: belum ada sumber data murah yang bisa dibaca tanpa LLM.
    """

    model_config = _FROZEN

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,40}$", description="nama job monitor")
    every: str = Field(default="5m", description="interval durasi, mis. 5m atau 1h")
    symbols: tuple[str, ...] = Field(min_length=1, max_length=20, description="simbol dipantau")
    move_pct: Money | None = Field(
        default=Decimal("2"),
        gt=0,
        le=50,
        description="ambang pergerakan harga (%) sejak bangun; null = mati",
    )
    funding_abs_gte: Money | None = Field(
        default=None, gt=0, le=10, description="perps: |funding per jam| (%) >= ambang ini"
    )
    balance_drop_pct: Money | None = Field(
        default=None,
        gt=0,
        le=100,
        description="saldo bebas mata uang dasar turun >= X% sejak bangun",
    )
    position_pnl_pct_lte: Money | None = Field(
        default=None, ge=-100, le=1000, description="PnL belum terealisasi posisi (%) <= ambang"
    )
    position_pnl_pct_gte: Money | None = Field(
        default=None, ge=-100, le=1000, description="PnL belum terealisasi posisi (%) >= ambang"
    )
    spread_pct_gte: Money | None = Field(
        default=None, gt=0, le=50, description="spread bid/ask (% dari mid) >= ambang"
    )
    cooldown: str | None = Field(
        default=None, description="jeda minimum antar bangun, mis. 30m; null = tanpa jeda"
    )

    @model_validator(mode="after")
    def _duration(self) -> Self:
        if not _is_duration(self.every):
            raise ValueError("monitor 'every' must be a duration such as 5m or 1h")
        if self.cooldown is not None and not _is_duration(self.cooldown):
            raise ValueError("monitor 'cooldown' must be a duration such as 30m or 1h")
        return self

    @model_validator(mode="after")
    def _triggers(self) -> Self:
        low, high = self.position_pnl_pct_lte, self.position_pnl_pct_gte
        if low is not None and high is not None and low >= high:
            raise ValueError("position_pnl_pct_lte must be below position_pnl_pct_gte")
        thresholds = (
            self.move_pct, self.funding_abs_gte, self.balance_drop_pct, low, high,
            self.spread_pct_gte,
        )  # fmt: skip
        if all(t is None for t in thresholds):
            raise ValueError(f"monitor {self.name!r} needs at least one trigger")
        return self


class PipelineScheduleConfig(BaseModel):
    """Pipeline papan terjadwal (F8, B49): tepat satu dari `every` (durasi) atau `cron`."""

    model_config = _FROZEN

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,40}$", description="nama template pipeline")
    every: str | None = Field(default=None, description="interval durasi, mis. 4h")
    cron: str | None = Field(default=None, description="cron 5-field di zona waktu scheduler")

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.every is None) == (self.cron is None):
            raise ValueError("pipeline schedule needs exactly one of 'every' or 'cron'")
        if self.every is not None and not _is_duration(self.every):
            raise ValueError("pipeline 'every' must be a duration such as 30m or 4h")
        return self

    @property
    def schedule(self) -> str:
        return self.every or self.cron or ""


class SchedulerConfig(BaseModel):
    model_config = _FROZEN

    timezone: str = Field(default="Asia/Jakarta", description="zona waktu jadwal cron")
    weekly_report: str | None = Field(
        default="0 8 * * 1", description="cron evaluasi mingguan (FR-EVAL-05); null = mati"
    )
    monitors: tuple[MonitorConfig, ...] = Field(default=(), description="job mode monitor")
    curator: str | None = Field(
        default="30 8 * * 1", description="cron kurator strategi (FR-SKL-04); null = mati"
    )
    pipelines: tuple[PipelineScheduleConfig, ...] = Field(
        default=(), max_length=20, description="pipeline papan terjadwal (F8, B49)"
    )

    @model_validator(mode="after")
    def _valid(self) -> Self:
        from taos.scheduler.schedule import Schedule, ScheduleError  # noqa: PLC0415 - cegah siklus

        try:
            Schedule.parse("1m", timezone=self.timezone)
            for cron in (self.weekly_report, self.curator, *(p.cron for p in self.pipelines)):
                if cron is not None:
                    Schedule.parse(cron, timezone=self.timezone)
        except ScheduleError as exc:
            raise ValueError(str(exc)) from None
        names = [m.name for m in self.monitors]
        if len(names) != len(set(names)):
            raise ValueError("monitor names must be unique")
        pipelines = [p.name for p in self.pipelines]
        if len(pipelines) != len(set(pipelines)):
            raise ValueError("scheduled pipeline names must be unique")
        return self


def _is_duration(text: str) -> bool:
    """Sama persis dengan parser runtime (review #84, M5: '05m' lolos config lalu crash)."""
    from taos.scheduler.schedule import Schedule, ScheduleError  # noqa: PLC0415 - cegah siklus

    try:
        return Schedule.parse(text).kind == "every"
    except ScheduleError:
        return False


class WebhookConfig(BaseModel):
    """Webhook masuk (FR-GW-06, FR-SEC-03, B54): hanya membangunkan agent, monitor, atau pipeline.

    Tidak pernah membuat order atau mengubah config/kill switch/batas risiko/allowlist. Rahasia
    bersama `WEBHOOK_SECRET` (>= 32 karakter) ada di `.env` profil, bukan di sini.
    """

    model_config = _FROZEN

    enabled: bool = Field(default=False, description="nyalakan endpoint webhook (default mati)")
    bind: str = Field(
        default="127.0.0.1", description="alamat bind: loopback atau IP Tailscale (100.64.0.0/10)"
    )
    port: int = Field(default=8788, ge=1, le=65535, description="port HTTP webhook")
    allowed_hosts: tuple[HostName, ...] = Field(
        default=(), max_length=10, description="nama Host tambahan, mis. nama MagicDNS Tailscale"
    )
    max_body_bytes: int = Field(
        default=2048, strict=True, ge=256, le=16384, description="ukuran body maksimum (byte)"
    )
    replay_window_s: int = Field(
        default=300, strict=True, ge=30, le=900, description="selisih timestamp maksimum (detik)"
    )
    per_source_per_minute: int = Field(
        default=10,
        strict=True,
        ge=1,
        le=120,
        description="permintaan per menit per alamat sumber (termasuk yang ditolak)",
    )
    global_per_minute: int = Field(
        default=6,
        strict=True,
        ge=1,
        le=120,
        description="permintaan TERAUTENTIKASI per menit dari semua sumber",
    )
    max_wakes_per_day: int = Field(
        default=10, strict=True, ge=0, le=200, description="giliran agent dari webhook per hari UTC"
    )
    max_pipeline_runs_per_day: int = Field(
        default=4, strict=True, ge=0, le=50, description="run pipeline dari webhook per hari UTC"
    )

    @model_validator(mode="after")
    def _loopback_or_tailscale(self) -> Self:
        try:
            ipaddress.ip_address(self.bind)
        except ValueError:
            raise ValueError("webhook.bind must be an IP address") from None
        if not trusted_plain_host(self.bind):
            raise ValueError(
                "webhook.bind: only loopback or a Tailscale address (100.64.0.0/10) is allowed"
            )
        return self
