"""Checklist promosi mode (U5, B63): syarat CLI yang SAMA + gerbang web di atasnya.

Syarat CLI datang dari `taos.promote.assess` (fungsi yang dipakai `taos profile promote`), tidak
disalin: syarat yang gagal di CLI gagal juga di web. Gerbang web hanya MENAMBAH (kill switch,
rekonsiliasi sekarang, fee tertunda, pemisahan hak, restart tertunda, doctor untuk mode target),
jadi web tidak pernah lebih longgar dari CLI. `unknown` (tidak bisa ditentukan) memblokir seperti
`fail`. Tidak ada jalur override.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from taos.backtest.command import BacktestSource
from taos.config.loader import ConfigError, parse_config
from taos.config.profile import ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.doctor import mode_checks
from taos.doctor_types import CheckResult
from taos.oms.reconcile import RECONCILE_MAX_AGE_S
from taos.promote import EvalOptions, Promotion, assess, in_place
from taos.settings.recent import loosenings_since
from taos.settings.yamltext import mode_text

_log = logging.getLogger("taos.promotion")
Status = Literal["pass", "fail", "unknown"]
FAILING_RECONCILIATION = frozenset({"mismatch", "error"})
LIVE_CHECKS_NOTE = "live checks (taos doctor --live) are not run from the web"
DELAYED_TARGETS = frozenset({"live_micro", "live"})
DEMOTIONS: dict[str, tuple[str, ...]] = {"live_micro": ("shadow",), "live": ("live_micro",)}
# Urutan = prioritas kode penolakan: gerbang keselamatan dulu, lalu "belum siap" umum.
GATE_CODES: tuple[tuple[str, str], ...] = (
    ("kill_switch_off", "kill_switch_active"),
    ("reconciliation_healthy", "reconciliation_unhealthy"),
    ("no_pending_tx_fees", "tx_fees_pending"),
    ("privilege_separation", "privsep_missing"),
    ("no_restart_pending", "restart_pending"),
    ("no_recent_loosening", "recent_loosening"),
)
LOOSENING_WINDOW = timedelta(hours=24)
LOOSENING_LABEL = "no risk loosening applied or staged in the last 24 h"


def settings_loosenings(paths: ProfilePaths, now: datetime) -> dict[str, datetime]:
    """Review M2: path -> saat pelonggaran terakhir (diterapkan/ditunda) dalam 24 jam, plus yang
    masih tertunda. Dibaca dari audit setelan U4a di state.db."""
    return loosenings_since(paths.state_db, now - LOOSENING_WINDOW)


@dataclass(frozen=True)
class Item:
    id: str
    label: str
    source: Literal["cli", "web"]
    status: Status
    detail: str
    value: str | None = None
    threshold: str | None = None

    def json(self) -> dict[str, object]:
        return {
            "id": self.id, "label": self.label, "source": self.source, "status": self.status,
            "value": self.value, "threshold": self.threshold, "detail": self.detail,
        }  # fmt: skip


@dataclass(frozen=True)
class Request:
    paper_profile: str | None = None
    script_profile: str | None = None
    baselines: bool = False

    def params(self) -> dict[str, object]:
        return {"paper_profile": self.paper_profile, "script_profile": self.script_profile}


@dataclass(frozen=True)
class Probes:
    """Fakta lingkungan dari daemon; tiap pembaca boleh gagal (= item `unknown`)."""

    running_mode: str | None
    kill_scopes: Callable[[], tuple[str, ...]]
    reconciliation: Callable[[str], tuple[str, datetime] | None]
    pending_fees: Callable[[str], int]
    privsep: Callable[[], CheckResult]
    doctor: Callable[[ProfilePaths, TaosConfig], tuple[CheckResult, ...]] = mode_checks
    loosenings: Callable[[ProfilePaths, datetime], dict[str, datetime]] = settings_loosenings
    source: BacktestSource | None = None


@dataclass(frozen=True)
class Checklist:
    profile: str
    promotion: Promotion
    running_mode: str | None
    items: tuple[Item, ...]
    warnings: tuple[str, ...]
    evaluated_at: datetime
    request: Request = Request()

    @property
    def paper_profile(self) -> str | None:
        return self.request.paper_profile

    @property
    def current_mode(self) -> str:
        return self.promotion.current

    @property
    def target(self) -> str | None:
        return self.promotion.target

    @property
    def applies_here(self) -> bool:
        return in_place(self.promotion)

    @property
    def blocked_by(self) -> tuple[str, ...]:
        return tuple(i.id for i in self.items if i.status != "pass")

    @property
    def ready(self) -> bool:
        return self.target is not None and not self.blocked_by

    @property
    def demotions(self) -> tuple[str, ...]:
        return DEMOTIONS.get(self.current_mode, ())

    def refusal(self) -> tuple[str, str] | None:
        """(result_code, pesan) penolakan promosi, atau None bila semua lulus."""
        failing = self.blocked_by
        if not failing:
            return None
        by_id = {i.id: i for i in self.items}
        for item_id, code in GATE_CODES:
            if item_id in failing:
                return code, f"{by_id[item_id].label}: {by_id[item_id].detail}"
        return "not_ready", "checklist items not passing: " + ", ".join(failing)


def evaluate(profile: str, request: Request, probes: Probes, now: datetime) -> Checklist:
    options = EvalOptions(request.script_profile, request.baselines, probes.source)
    result = assess(profile, paper_profile=request.paper_profile, at=now, options=options)
    items = [_cli_item(c.id, c.name, c.ok, c.detail, c.value, c.threshold)
             for c in result.criteria]  # fmt: skip
    warnings = [text for s in (result.evaluation.strategies if result.evaluation else ())
                for text in s.warnings]  # fmt: skip
    if in_place(result) and result.target is not None:
        gates, notes = _web_items(profile_paths(profile), result.target, probes, now)
        items.extend(gates)
        warnings.extend(notes)
    return Checklist(profile, result, probes.running_mode, tuple(items), tuple(warnings), now,
                     request)  # fmt: skip


def _cli_item(  # noqa: PLR0913, PLR0917 - satu kriteria CLI
    item_id: str, label: str, ok: bool, detail: str, value: str | None, threshold: str | None
) -> Item:
    return Item(item_id, label, "cli", "pass" if ok else "fail", detail, value, threshold)


def _web_items(
    paths: ProfilePaths, target: str, probes: Probes, now: datetime
) -> tuple[list[Item], list[str]]:
    current = _guard("config_readable", "config readable", lambda: _load(paths))
    if isinstance(current, Item):
        return [current], [LIVE_CHECKS_NOTE]
    venues = [n for n, v in current.venues.items() if v.type != "paper"]
    items = [
        _gate("kill_switch_off", "kill switch off", lambda: _kill(probes)),
        _gate("reconciliation_healthy", "reconciliation healthy now",
              lambda: _reconciliation(venues, probes, now)),
        _gate("no_pending_tx_fees", "no unbooked transaction fees", lambda: _fees(venues, probes)),
        _gate("privilege_separation", "dashboard privilege separation",
              lambda: _privsep(probes)),
        _gate("no_restart_pending", "no restart pending",
              lambda: _restart(current.mode, probes.running_mode)),
    ]  # fmt: skip
    if target in DELAYED_TARGETS:  # review M2: demosi -> longgarkan -> promosi tidak memotong tunda
        items.append(_gate("no_recent_loosening", LOOSENING_LABEL,
                           lambda: _loosening(probes.loosenings(paths, now))))  # fmt: skip
    doctor, notes = _doctor(paths, target, probes)
    return [*items, *doctor], [*notes, LIVE_CHECKS_NOTE]


type Verdict = tuple[Status, str, str | None, str | None]


def _gate(item_id: str, label: str, check: Callable[[], Verdict]) -> Item:
    try:
        status, detail, value, threshold = check()
    except Exception as exc:
        _log.warning("promotion check %s failed: %s", item_id, type(exc).__name__)
        return Item(item_id, label, "web", "unknown", f"could not be read: {type(exc).__name__}")
    return Item(item_id, label, "web", status, detail, value, threshold)


def _guard(item_id: str, label: str, load: Callable[[], TaosConfig]) -> TaosConfig | Item:
    try:
        return load()
    except Exception as exc:
        return Item(item_id, label, "web", "unknown", f"could not be read: {type(exc).__name__}")


def _load(paths: ProfilePaths) -> TaosConfig:
    return parse_config(paths.config.read_text(encoding="utf-8"))


def _kill(probes: Probes) -> Verdict:
    scopes = probes.kill_scopes()
    if scopes:
        return "fail", "a kill switch is active: resume first", ", ".join(scopes), "none"
    return "pass", "no kill switch is active", "none", "none"


def _reconciliation(venues: list[str], probes: Probes, now: datetime) -> Verdict:
    if not venues:
        return "pass", "no live venue to reconcile", None, None
    parts: list[str] = []
    bad: list[str] = []
    for venue in venues:
        found = probes.reconciliation(venue)
        if found is None:
            parts.append(f"{venue}: none")
            bad.append(venue)
            continue
        status, at = found
        age = int((now - at).total_seconds())
        parts.append(f"{venue}: {status} {age}s")
        if status in FAILING_RECONCILIATION or age > RECONCILE_MAX_AGE_S:
            bad.append(venue)
    threshold = f"ok, <= {RECONCILE_MAX_AGE_S}s"
    if bad:
        detail = f"not healthy: {', '.join(bad)} (mismatch/error, stale or never reconciled)"
        return "fail", detail, "; ".join(parts), threshold
    detail = "every live venue reconciled recently without mismatch"
    return "pass", detail, "; ".join(parts), threshold


def _fees(venues: list[str], probes: Probes) -> Verdict:
    pending = sum(probes.pending_fees(v) for v in venues)
    if pending:
        detail = f"{pending} transaction fee(s) not booked yet (B56)"
        return "fail", detail, str(pending), "0"
    return "pass", "no unbooked transaction fee", "0", "0"


def _privsep(probes: Probes) -> Verdict:
    found = probes.privsep()
    status: Status = "pass" if found.status == "ok" else "fail"
    return status, found.detail, None, None


def _restart(config_mode: str, running: str | None) -> Verdict:
    if running is None:
        return "unknown", "running mode unknown", config_mode, None
    if config_mode != running:
        detail = f"config.yaml says {config_mode} but taos run runs {running}: restart it first"
        return "fail", detail, config_mode, running
    return "pass", "config.yaml mode equals the running mode", config_mode, running


def _loosening(found: dict[str, datetime]) -> Verdict:
    threshold = "0 in 24 h"
    if not found:
        return "pass", "no loosening applied or staged in the last 24 h", "0", threshold
    path, at = max(found.items(), key=lambda item: item[1])
    until = (at + LOOSENING_WINDOW).isoformat().replace("+00:00", "Z")
    detail = (
        f"{len(found)} setting(s) loosened or staged for loosening in the last 24 h (latest"
        f" {path}); promotion possible after {until} and once nothing is staged"
    )
    return "fail", detail, str(len(found)), threshold


def _doctor(paths: ProfilePaths, target: str, probes: Probes) -> tuple[list[Item], list[str]]:
    label = f"config.yaml valid with mode: {target}"
    try:
        config = parse_config(mode_text(paths.config.read_text(encoding="utf-8"), target))
    except ConfigError as exc:
        issues = "; ".join(str(i) for i in exc.issues)[:400]
        detail = f"{exc}{': ' + issues if issues else ''}"
        return [Item("target_config_valid", label, "web", "fail", detail)], []
    except (OSError, UnicodeDecodeError) as exc:
        detail = f"could not be read: {type(exc).__name__}"
        return [Item("target_config_valid", label, "web", "unknown", detail)], []
    items = [Item("target_config_valid", label, "web", "pass", "valid")]
    notes: list[str] = []
    try:
        checks = probes.doctor(paths, config)
    except Exception as exc:
        detail = f"could not run: {type(exc).__name__}"
        return [*items, Item("doctor", "taos doctor", "web", "unknown", detail)], notes
    for check in checks:
        status: Status = "fail" if check.status == "fail" else "pass"
        items.append(Item(f"doctor:{check.name}", f"doctor {check.name} ({target})", "web",
                          status, check.detail))  # fmt: skip
        if check.status == "warn":
            notes.append(f"doctor {check.name}: {check.detail}")
    return items, notes
