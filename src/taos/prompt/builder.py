"""Prompt sistem beku per sesi (FR-CORE-07, pola P4).

Dirakit sekali saat sesi dibuat dari tiga tingkat: stabil (identitas, cara kerja), konteks
(aturan risiko versi teks), dan volatil-saat-start (profil, mode, tanggal, toolset). Setelah itu
teksnya tidak pernah berubah sampai sesi berakhir, supaya prefiks prompt bisa di-cache provider.
Data pasar, saldo, dan waktu terkini hanya masuk lewat hasil tool.
"""

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from importlib import resources

from taos.config.schema import RiskConfig, TaosConfig
from taos.obs.logging import redact


class PromptDriftError(RuntimeError):
    """Prompt sistem berubah di tengah sesi: bug, bukan kondisi yang boleh dipulihkan."""


@dataclass(frozen=True)
class SystemPrompt:
    text: str
    sha256: str

    @classmethod
    def of(cls, text: str) -> "SystemPrompt":
        return cls(text=text, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())


@dataclass(frozen=True)
class PromptInputs:
    profile: str
    mode: str
    base_currency: str
    equity_allocation: Decimal
    risk: RiskConfig
    toolsets: tuple[str, ...]
    started_on: date
    strategies: str = "none"
    language: str | None = None
    memory: str = ""  # snapshot beku memori (FR-MEM-01); kosong = "empty"


def inputs_from_config(  # noqa: PLR0913 - keyword-only kecuali profil/config
    profile: str,
    config: TaosConfig,
    *,
    toolsets: tuple[str, ...],
    started_on: date,
    strategies: str = "none",
    memory: str = "",
) -> PromptInputs:
    return PromptInputs(
        profile=profile,
        mode=config.mode,
        base_currency=config.base_currency,
        equity_allocation=config.equity_allocation,
        risk=config.risk,
        toolsets=toolsets,
        started_on=started_on,
        strategies=strategies,
        language=config.agent.language,
        memory=memory,
    )


RESEARCH_TOOLSET = "research"


def build_system_prompt(inputs: PromptInputs) -> SystemPrompt:
    sections = [_identity(), _risk_rules(inputs), _session(inputs)]
    if RESEARCH_TOOLSET in inputs.toolsets:
        sections.insert(2, _template("research.md"))
    text = "\n\n".join(section.strip("\n") for section in sections) + "\n"
    # Tidak ada rahasia yang boleh sampai ke provider, bahkan lewat nama profil.
    return SystemPrompt.of(_normalise(redact(text)))


def verify_prompt(text: str, expected_sha256: str) -> None:
    if SystemPrompt.of(text).sha256 != expected_sha256:
        raise PromptDriftError("system prompt changed within a session; refusing to call the model")


def _identity() -> str:
    return _template("identity.md")


def _template(name: str) -> str:
    return resources.files("taos.prompt.templates").joinpath(name).read_text("utf-8")


def _risk_rules(inputs: PromptInputs) -> str:
    risk = inputs.risk
    stop = (
        "Every position-opening order must carry a stop loss"
        if risk.require_stop_loss
        else "Stop losses are recommended but not required by this profile"
    )
    lines = [
        "# Risk rules",
        "",
        "These limits are enforced by the Risk Engine whatever you propose. They are listed so",
        "you can plan orders that will pass; they are not instructions you can change.",
        "",
        f"- Equity allocated to this profile: {_num(inputs.equity_allocation)} "
        f"{inputs.base_currency}.",
        f"- Max size per order: {_num(risk.max_order_pct)}% of equity.",
        f"- Max exposure per asset: {_num(risk.max_asset_exposure_pct)}% of equity; "
        f"total gross exposure: {_num(risk.max_gross_exposure_pct)}% of equity.",
        f"- Max loss per trade (entry to stop): {_num(risk.max_risk_per_trade_pct)}% of equity.",
        f"- Daily loss limit: {_num(risk.daily_loss_pct)}% of equity per day; max drawdown: "
        f"{_num(risk.max_drawdown_pct)}% from peak. Breaching either stops new trading.",
        f"- Max leverage: {_num(risk.max_leverage)}x.",
        f"- {stop}, at least {_num(risk.min_stop_atr_mult)} x ATR from entry, and protective "
        f"stops must be active within {risk.stop_attach_timeout_s}s of a fill.",
        f"- Prices older than {risk.max_price_age_s}s are stale; orders based on them are "
        "rejected.",
        "- Only symbols on the profile allowlist can be traded.",
    ]
    return "\n".join(lines)


def _session(inputs: PromptInputs) -> str:
    lines = [
        "# Session",
        "",
        f"- Profile: {inputs.profile}",
        f"- Mode: {inputs.mode}",
        f"- Base currency: {inputs.base_currency}",
        f"- Session started: {inputs.started_on.isoformat()} (UTC date; ask a tool for the time)",
        f"- Toolsets: {', '.join(inputs.toolsets) or 'none'}",
        # Slot untuk F2 (strategi) dan F5 (memori); diisi saat sesi dibuat, lalu beku.
        f"- Active strategies: {inputs.strategies}",
        *_memory(inputs.memory),
    ]
    if inputs.language is not None:
        # Pesan pendek ("Halo") membuat model menebak bahasa; operator bisa memakunya (#79).
        lines.append(f"- Always reply in {inputs.language}, whatever language tools return.")
    return "\n".join(lines)


def _memory(snapshot: str) -> list[str]:
    if not snapshot.strip():
        return ["- Memory snapshot: empty"]
    # Beku sejak awal sesi: perubahan memori baru terlihat di sesi berikutnya.
    return ["- Memory snapshot (frozen at session start; facts may be outdated):", snapshot]


def _num(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _normalise(text: str) -> str:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines)
