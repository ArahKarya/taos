"""Validator aksi autopilot (A1 §3): kode, bukan prompt. Aksi yang gagal = `rejected` + alasan.

Katalog tetap: `activate`, `pause`, `tune`, `backtest`, `hold`. Nama lain tidak ada jalannya. Kuota,
cooldown, dan `max_active` dihitung berurutan di dalam satu siklus: aksi yang lolos lebih dulu
ikut terhitung untuk aksi berikutnya. Strategi `pinned: true` tidak pernah disentuh (`pinned`);
strategi yang dijeda/diarsip operator tidak diaktifkan/di-tune sampai operator membukanya lagi
(`operator_veto`). Galat tak terduga di validator = `bad_params`, tidak pernah menghentikan siklus.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import cast

from taos.autopilot.decision import Proposal
from taos.autopilot.overfit_gate import OverfitFacts, check
from taos.autopilot.tune import MAX_PATHS, TuneError, check_change, tuned_text
from taos.config.autopilot_schema import AutopilotConfig
from taos.skills.loader import StrategyError, parse_strategy
from taos.skills.schema import StrategySpec

CATALOGUE = ("activate", "pause", "tune", "backtest", "hold")
KEYS: Mapping[str, frozenset[str]] = MappingProxyType({
    "activate": frozenset({"strategy", "reason"}),
    "pause": frozenset({"strategy", "reason"}),
    "tune": frozenset({"strategy", "params", "reason"}),
    "backtest": frozenset({"strategy", "mode", "days", "grid", "reason"}),
    "hold": frozenset({"reason"}),
})  # fmt: skip
MAX_REASON = 500
MIN_DAYS, MAX_DAYS = 30, 365
MAX_GRID_ENTRIES = 4
MAX_GRID_COMBINATIONS = 12
_GRID = re.compile(r"[a-z0-9_.]{1,64}=[0-9.,-]{1,100}")


@dataclass(frozen=True)
class StrategyView:
    name: str
    spec: StrategySpec
    text: str
    sha256: str
    # Jangkar tune (M1): teks versi operator, atau baseline autopilot yang tersimpan. None = belum
    # ada; tune pertama menyimpan teks berkas sekarang sebagai baseline (`baseline_from = file`).
    baseline: str | None = None
    baseline_from: str = "file"


@dataclass(frozen=True)
class Facts:
    """Semua yang dinilai validator, dikumpulkan deterministik sebelum siklus."""

    config: AutopilotConfig
    mode: str
    real_money: bool
    venue: str | None
    allowlist: tuple[str, ...]
    strategies: Mapping[str, StrategyView]
    actions_used: int
    backtests_used: int
    last_change: Mapping[str, datetime]
    evidence_ok: Mapping[str, bool]
    now: datetime
    # Aktivasi/jeda yang sudah lolos lebih dulu di siklus ini.
    turned_on: frozenset[str] = field(default_factory=frozenset[str])
    turned_off: frozenset[str] = field(default_factory=frozenset[str])
    # Dijeda/diarsip operator sesudah perubahan autopilot terakhir (M4).
    vetoed: frozenset[str] = field(default_factory=frozenset[str])
    # Hanya ada satu slot job backtest (U3): job yang masih antre/berjalan saat siklus mulai, dan
    # backtest yang sudah lolos di siklus ini, membuat usulan backtest berikutnya pasti ditolak
    # eksekutor. Ditolak di sini agar tidak menghabiskan kuota harian.
    backtest_busy: bool = False
    cycle_backtests: int = 0
    # Mesin backtest butuh venue `paper` di config (fail-closed: tanpa bukti = tidak tersedia).
    backtest_available: bool = False
    # (strategi, mode) yang job terakhirnya gagal dalam cooldown: job gagal tidak memakan kuota,
    # jadi pengulangan yang sama dibatasi di sini.
    backtest_failed: frozenset[tuple[str, str]] = field(default_factory=frozenset[tuple[str, str]])
    # Bukti overfitting per strategi (DSR + Monte Carlo dari backtest terbaru atas teks yang
    # sama); tanpa entri = belum diperiksa = aktivasi ditolak (`overfit_gate`, fail-closed).
    overfit: Mapping[str, OverfitFacts] = field(default_factory=dict[str, OverfitFacts])
    # Biaya minimum yang boleh diasumsikan backtest sebagai bukti (fee venue paper profil dan
    # slippage bawaan CLI); bukti dengan biaya lebih rendah (mis. 0 dari UI web) tidak dihitung.
    min_fee_bps: Decimal = Decimal(10)
    min_slippage_bps: Decimal = Decimal(5)

    @property
    def active(self) -> frozenset[str]:
        found = {n for n, s in self.strategies.items() if s.spec.status == "active"}
        return frozenset((found | self.turned_on) - self.turned_off)


@dataclass(frozen=True)
class Verdict:
    action: str
    ok: bool
    code: str
    detail: str
    strategy: str | None = None
    params: Mapping[str, object] = field(default_factory=dict[str, object])
    reason: str | None = None
    content: str | None = None  # tune: teks SKILL.md baru
    sha256: str | None = None  # isi berkas yang divalidasi (H3: berkas berubah = ditolak eksekutor)


class Rejected(Exception):  # noqa: N818 - hasil normal aturan
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def validate_all(proposals: tuple[Proposal, ...], facts: Facts) -> tuple[Verdict, ...]:
    verdicts: list[Verdict] = []
    current = facts
    for proposal in proposals:
        verdict = validate_one(proposal, current)
        verdicts.append(verdict)
        if verdict.ok:
            current = _after(current, verdict)
    return tuple(verdicts)


def _after(facts: Facts, verdict: Verdict) -> Facts:
    name = verdict.strategy
    if verdict.action == "backtest":
        return replace(facts, backtests_used=facts.backtests_used + 1,
                       cycle_backtests=facts.cycle_backtests + 1)  # fmt: skip
    if verdict.action == "hold" or name is None:
        return facts
    on, off = set(facts.turned_on), set(facts.turned_off)
    if verdict.action == "activate":
        on.add(name)
        off.discard(name)
    elif verdict.action == "pause":
        off.add(name)
        on.discard(name)
    changes = {**facts.last_change, name: facts.now}
    return replace(facts, actions_used=facts.actions_used + 1, turned_on=frozenset(on),
                   turned_off=frozenset(off), last_change=changes)  # fmt: skip


def validate_one(proposal: Proposal, facts: Facts) -> Verdict:
    name = proposal.action
    strategy = proposal.get("strategy")
    shown = strategy if isinstance(strategy, str) else None
    try:
        reason = _common(proposal)
        checker = _CHECKS[name]
        params, content = checker(proposal, facts)
    except Rejected as exc:
        return _rejected(proposal, shown, exc.code, exc.detail)
    except Exception as exc:  # aksi cacat apa pun = ditolak; siklus jalan terus (M3)
        return _rejected(proposal, shown, "bad_params", f"{type(exc).__name__} while validating")
    found = facts.strategies.get(shown) if shown is not None else None
    sha = None if found is None else found.sha256
    return Verdict(
        name, True, "ok", _advisory(name, shown, facts), shown, params, reason, content, sha
    )


def _rejected(proposal: Proposal, shown: str | None, code: str, detail: str) -> Verdict:
    return Verdict(proposal.action, False, code, detail, shown, _raw_params(proposal),
                   _text(proposal.get("reason")))  # fmt: skip


def _raw_params(proposal: Proposal) -> dict[str, object]:
    return {k: v for k, v in proposal.fields.items() if k not in {"strategy", "reason"}}


def _text(value: object) -> str | None:
    return value[:MAX_REASON] if isinstance(value, str) else None


def _common(proposal: Proposal) -> str:
    if proposal.action not in CATALOGUE:
        raise Rejected("unknown_action", f"{proposal.action!r} is not in the autopilot catalogue")
    extra = sorted(set(proposal.fields) - KEYS[proposal.action])
    if extra:
        raise Rejected("forbidden_field", f"unknown keys: {', '.join(extra)[:200]}")
    reason = proposal.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON:
        raise Rejected("bad_reason", f"a reason of 1..{MAX_REASON} characters is required")
    if any(ord(c) < 32 and c not in "\n\t" for c in reason):
        raise Rejected("bad_reason", "the reason contains control characters")
    return reason.strip()


def _strategy(proposal: Proposal, facts: Facts) -> StrategyView:
    name = proposal.get("strategy")
    found = facts.strategies.get(name) if isinstance(name, str) else None
    if found is None:
        raise Rejected("unknown_strategy", f"strategy {name!r} does not exist or does not load")
    if found.spec.pinned:
        raise Rejected("pinned", f"{found.name} is pinned by the operator")
    return found


def _not_vetoed(facts: Facts, name: str) -> None:
    if name in facts.vetoed:
        raise Rejected("operator_veto", f"the operator paused/archived {name}; only the operator"
                       " re-enables it")  # fmt: skip


def dev_unlimited(facts: Facts) -> bool:
    """Mode pengembangan (operator 13 Nov): tanpa kuota/cooldown, TIDAK PERNAH di uang
    sungguhan (loader sudah menolak; ini pertahanan berlapis)."""
    return facts.config.dev_mode and not facts.real_money


def _cooldown(facts: Facts, name: str) -> None:
    if dev_unlimited(facts):
        return
    last = facts.last_change.get(name)
    wait = timedelta(hours=facts.config.cooldown_hours)
    if last is not None and facts.now - last < wait:
        raise Rejected("cooldown", f"{name} changed at {last.isoformat()}; cooldown {wait}")


def _quota(facts: Facts) -> None:
    if dev_unlimited(facts):
        return
    if facts.actions_used >= facts.config.max_actions_per_day:
        raise Rejected("quota", f"{facts.actions_used} of {facts.config.max_actions_per_day}"
                       " changing actions used today")  # fmt: skip


type Checked = tuple[dict[str, object], str | None]


def _hold(_proposal: Proposal, _facts: Facts) -> Checked:
    return {}, None


def _pause(proposal: Proposal, facts: Facts) -> Checked:
    # Mengurangi risiko: selalu boleh (tanpa kuota/cooldown), tetap tercatat dan terhitung.
    view = _strategy(proposal, facts)
    if view.spec.status != "active":
        raise Rejected("not_active", f"{view.name} is {view.spec.status}, not active")
    return {}, None


def _activate(proposal: Proposal, facts: Facts) -> Checked:
    view = _strategy(proposal, facts)
    _not_vetoed(facts, view.name)
    spec = view.spec
    if spec.status not in {"draft", "watch"}:
        raise Rejected("bad_status", f"{view.name} is {spec.status}; only draft/watch activate")
    if len(facts.active | {view.name}) > facts.config.max_active:
        raise Rejected("max_active", f"at most {facts.config.max_active} active strategies")
    _allowlisted(spec, facts)
    if spec.created_by == "agent" and facts.mode != "paper":
        raise Rejected("agent_strategy_paper_only", "agent-made strategies run on paper only")
    _cooldown(facts, view.name)
    _quota(facts)
    if facts.real_money and not facts.evidence_ok.get(view.name, False):
        raise Rejected("no_evidence", "real money needs Q1 live or walk-forward evidence"
                       " (strong/suggestive, >= 20 episodes)")  # fmt: skip
    _overfit_gate(facts, view.name)
    return {}, None


def _overfit_failure(facts: Facts, name: str) -> tuple[str, str] | None:
    return check(facts.overfit.get(name), now=facts.now, min_fee_bps=facts.min_fee_bps,
                 min_slippage_bps=facts.min_slippage_bps)  # fmt: skip


def _overfit_gate(facts: Facts, name: str) -> None:
    """Uang sungguhan: gerbang anti-overfitting MEMBLOKIR. Ambangnya bukan input agen dan
    `dev_mode` tidak berpengaruh. Di paper/testnet ia advisori (`_advisory`)."""
    failed = _overfit_failure(facts, name)
    if failed is not None and facts.real_money:
        raise Rejected(*failed)


def _advisory(action: str, name: str | None, facts: Facts) -> str:
    """Aktivasi lolos di profil non-uang-sungguhan: kode gerbang yang SEHARUSNYA menolak dicatat
    di `detail` (jurnal keputusan memuat kode di depan ':')."""
    if action != "activate" or name is None or facts.real_money:
        return ""
    failed = _overfit_failure(facts, name)
    return "" if failed is None else f"{failed[0]}: advisory, not real money; {failed[1]}"


def _allowlisted(spec: StrategySpec, facts: Facts) -> None:
    if facts.venue is None or (spec.venues and facts.venue not in spec.venues):
        raise Rejected("not_allowlisted", f"{spec.name} does not run on venue {facts.venue}")
    missing = [s for s in spec.symbols if s not in facts.allowlist]
    if missing:
        raise Rejected("not_allowlisted", f"not on the allowlist: {', '.join(missing)}")


def _tune(proposal: Proposal, facts: Facts) -> Checked:
    view = _strategy(proposal, facts)
    _not_vetoed(facts, view.name)
    if view.spec.status == "archived":
        raise Rejected("bad_status", f"{view.name} is archived")
    baseline = _baseline(view)
    raw = proposal.get("params")
    if not isinstance(raw, dict) or not 1 <= len(cast("dict[str, object]", raw)) <= MAX_PATHS:
        raise Rejected("bad_params", f"params must map 1..{MAX_PATHS} paths to numbers")
    values: dict[str, Decimal | int] = {}
    try:
        for path, value in cast("dict[str, object]", raw).items():
            values[path] = check_change(view.spec, path, value, baseline)
        content = tuned_text(view.text, values)
    except TuneError as exc:
        raise Rejected(exc.code, exc.message) from None
    _parsed(content, view)
    _cooldown(facts, view.name)
    _quota(facts)
    return dict(values), content


def _baseline(view: StrategyView) -> StrategySpec | None:
    if view.baseline is None:
        return None
    try:
        return parse_strategy(view.baseline, _folder(view)).spec
    except StrategyError:
        return None  # baseline tak terbaca: hanya batas ±50% dari nilai sekarang + lantai


def _parsed(content: str, view: StrategyView) -> None:
    try:
        spec = parse_strategy(content, _folder(view)).spec
    except StrategyError as exc:
        raise Rejected("invalid_spec", str(exc)[:300]) from None
    if spec.model_dump(exclude={"signals", "stop", "sizing"}) != view.spec.model_dump(
        exclude={"signals", "stop", "sizing"}
    ):
        raise Rejected("forbidden_field", "only signal/stop/sizing numbers may change")


def _folder(view: StrategyView) -> Path:
    return Path(view.name) / "SKILL.md"


def _backtest(proposal: Proposal, facts: Facts) -> Checked:
    _strategy(proposal, facts)
    mode, days, grid = proposal.get("mode"), proposal.get("days"), proposal.get("grid")
    if mode not in {"run", "walkforward"}:
        raise Rejected("bad_mode", "mode must be run or walkforward")
    if isinstance(days, bool) or not isinstance(days, int) or not MIN_DAYS <= days <= MAX_DAYS:
        raise Rejected("bad_days", f"days must be an integer {MIN_DAYS}..{MAX_DAYS}")
    entries = _grid(grid, mode)
    if not facts.backtest_available:
        raise Rejected("backtest_unavailable", "the profile has no paper venue for backtests")
    dev = dev_unlimited(facts)
    if not dev and (proposal.get("strategy"), mode) in facts.backtest_failed:
        raise Rejected("backtest_failed_recently", f"the last {mode} job of this strategy failed"
                       " within the cooldown")  # fmt: skip
    if facts.cycle_backtests >= 1:
        raise Rejected("one_backtest_per_cycle", "only one backtest job can run at a time")
    if facts.backtest_busy:
        raise Rejected("backtest_slot_busy", "a backtest job is still queued or running")
    if not dev and facts.backtests_used >= facts.config.max_backtests_per_day:
        raise Rejected("backtest_quota", f"{facts.backtests_used} of"
                       f" {facts.config.max_backtests_per_day} backtests used today")  # fmt: skip
    params: dict[str, object] = {"mode": mode, "days": days}
    if entries:
        params["grid"] = entries
    return params, None


def _grid(value: object, mode: object) -> list[str]:
    if value is None:
        return []
    if mode != "walkforward":
        raise Rejected("bad_grid", "grid is a walk-forward option")
    items = cast("list[object]", value) if isinstance(value, list) else None
    if items is None or not 1 <= len(items) <= MAX_GRID_ENTRIES:
        raise Rejected("bad_grid", f"grid must list 1..{MAX_GRID_ENTRIES} path=v1,v2 entries")
    if not all(isinstance(v, str) and _GRID.fullmatch(v) for v in items):
        raise Rejected("bad_grid", "grid entries look like signals.0.fast=10,20")
    combinations = 1
    for entry in cast("list[str]", items):
        combinations *= len(entry.split("=", 1)[1].split(","))
    if combinations > MAX_GRID_COMBINATIONS:
        raise Rejected("bad_grid", f"{combinations} combinations; at most {MAX_GRID_COMBINATIONS}")
    return [str(v) for v in items]


_CHECKS: Mapping[str, Callable[[Proposal, Facts], Checked]] = MappingProxyType({
    "activate": _activate, "pause": _pause, "tune": _tune, "backtest": _backtest, "hold": _hold,
})  # fmt: skip
