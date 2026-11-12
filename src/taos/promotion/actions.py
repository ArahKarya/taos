"""Aksi promosi/demosi mode di daemon (U5, B63) + bacaan `ui.promotion`.

Dieksekusi lewat `ActionService` U3 (identitas dari config daemon, konfirmasi, laju,
idempotensi, `ui_actions`). Di sini: checklist dievaluasi ULANG di setiap aksi (tidak pernah
mempercayai hasil yang ditampilkan dashboard), promosi ke live_micro/live hanya lewat stage +
cool-off yang diukur jam DAEMON, tanpa override. Setiap keputusan (berhasil atau ditolak oleh
aturan) masuk `promotion_events`.
"""

import logging
import re
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.doctor_dashboard import privsep_check
from taos.doctor_types import CheckResult
from taos.heartbeat import latest_reconciliation
from taos.journal import db
from taos.oms.tx_fees import pending_tx_fees
from taos.privsep import DASHBOARD_USER, principal
from taos.promotion.checklist import (
    DELAYED_TARGETS,
    DEMOTIONS,
    Checklist,
    Probes,
    Request,
    evaluate,
)
from taos.promotion.config_write import write_mode
from taos.promotion.journal import PromotionEvent, PromotionJournal, Stage
from taos.promotion.view import (
    COMMIT_WINDOW_S,
    COOL_OFF_S,
    checklist_json,
    iso,
    unavailable_json,
)
from taos.runtime import TradingRuntime
from taos.settings.files import SettingsWriteError
from taos.settings.store import SettingsStore
from taos.shutdown import open_positions
from taos.webactions.service import Context, Executor
from taos.webactions.store import Outcome

_log = logging.getLogger("taos.promotion")
READ_TTL_S = 10.0  # = jeda minimum antar evaluasi penuh per kunci (review L2)
READ_CACHE_MAX = 16  # kunci (paper, script, baselines) yang diingat; terlama dibuang dulu
_PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
LIVE_RUNNING = frozenset({"live_micro", "live"})
type Clock = Callable[[], datetime]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def runtime_probes(paths: ProfilePaths, config: TaosConfig, runtime: TradingRuntime) -> Probes:
    """Fakta dari daemon yang sedang berjalan: kill switch di bawah lock OMS, rekonsiliasi dan
    fee dari journal, pemisahan hak dari pemeriksaan statis `taos doctor`."""
    oms = runtime.oms

    def kill_scopes() -> tuple[str, ...]:
        with oms.lock:
            state = oms.killswitch.state()
        found = [f"global: {state.global_mode}"] if state.global_mode else []
        return (*found, *(f"{v}: {m}" for v, m in sorted(state.venues.items())))

    def fees(venue: str) -> int:
        with closing(db.connect(paths.trades_db)) as conn:
            return pending_tx_fees(conn, venue)

    return Probes(
        running_mode=config.mode, kill_scopes=kill_scopes,
        reconciliation=lambda venue: latest_reconciliation(paths.trades_db, venue),
        pending_fees=fees, privsep=lambda: privsep_check(paths, principal(DASHBOARD_USER)),
    )  # fmt: skip


@dataclass(frozen=True)
class PromotionParts:
    """Titik injeksi test; bawaan = produksi."""

    clock: Clock = _utcnow
    privsep: Callable[[ProfilePaths], CheckResult] | None = None
    positions: Callable[[], int] | None = None


class PromotionActions:
    def __init__(
        self,
        paths: ProfilePaths,
        config: TaosConfig,
        runtime: TradingRuntime,
        parts: PromotionParts | None = None,
        *,
        write_lock: "threading.Lock | None" = None,
    ) -> None:
        self._paths = paths
        # = SettingsActions.lock (U4a): config.yaml punya satu penulis per profil.
        self._write_lock = write_lock or threading.Lock()
        self._config = config
        self._parts = parts or PromotionParts()
        probes = runtime_probes(paths, config, runtime)
        if self._parts.privsep is not None:
            check = self._parts.privsep
            probes = replace(probes, privsep=lambda: check(paths))
        self._probes = probes
        self._positions = self._parts.positions or (lambda: len(open_positions(runtime.oms)))
        self._journal = PromotionJournal(paths.state_db, clock=self._parts.clock)
        self._lock = threading.Lock()  # satu keputusan promosi sekaligus per profil
        self._read_lock = threading.Lock()
        self._cache: dict[tuple[object, ...], tuple[float, dict[str, object]]] = {}

    def executors(self) -> dict[str, Executor]:
        return {"promote": self.promote, "promote-commit": self.commit,
                "promote-cancel": self.cancel, "demote": self.demote}  # fmt: skip

    def _now(self) -> datetime:
        return self._parts.clock()

    def _evaluate(self, request: Request) -> Checklist:
        return evaluate(self._paths.name, request, self._probes, self._now())

    # --- ui.promotion (baca) --------------------------------------------------------------

    def read(self, params: dict[str, object]) -> dict[str, object]:
        request = _request(params)
        key = (request.paper_profile, request.script_profile, request.baselines)
        with self._read_lock:  # evaluasi berat: satu sekaligus, cache singkat
            now = self._now()
            cached = self._cache.get(key)
            if cached is not None and (now.timestamp() - cached[0]) < READ_TTL_S:
                return cached[1]
            self._cache.pop(key, None)  # disisip ulang di akhir: urutan = umur
            try:
                data = checklist_json(self._evaluate(request), self._journal.open_stage(), now)
            except (ValueError, ConfigError, sqlite3.Error, OSError) as exc:
                _log.warning("promotion checklist failed: %s", type(exc).__name__)
                data = {
                    **unavailable_json(self._paths.name, "evaluation_failed", self._config.mode),
                    "guidance": str(exc)[:300],
                }
            self._cache[key] = (now.timestamp(), data)
            while len(self._cache) > READ_CACHE_MAX:  # dict menjaga urutan sisip: terlama dulu
                del self._cache[next(iter(self._cache))]
            return data

    def _forget(self) -> None:
        with self._read_lock:
            self._cache = {}

    # --- promote ---------------------------------------------------------------------------

    def promote(self, params: dict[str, object], ctx: Context) -> Outcome:
        target = str(params["target"])
        request = Request(_opt(params, "paper_profile"), _opt(params, "script_profile"))
        with self._lock:
            checklist = self._evaluate(request)
            refused = self._gate(checklist, target, ctx)
            if refused is not None:
                return refused
            if self._journal.open_stage() is not None:
                return self._refuse(
                    ctx,
                    "already_staged",
                    "a promotion is already staged; commit or cancel it",
                    checklist.current_mode,
                    target,
                )
            if target not in DELAYED_TARGETS:  # tidak ada hari ini; aturan tetap satu tempat
                return self._apply(checklist, target, None, ctx)
            outcome = self._stage(checklist, target, request, ctx)
        self._forget()
        return outcome

    def _gate(
        self, checklist: Checklist, target: str, ctx: Context, stage_id: str | None = None
    ) -> Outcome | None:
        """Aturan yang sama untuk stage dan commit; tidak ada jalan pintas atau override."""
        current = checklist.current_mode
        found = _rule(checklist, target)
        if found is None:
            return None
        code, message = found
        failed = () if code in _MODE_CODES else checklist.blocked_by
        return self._refuse(ctx, code, message, current, target, stage_id=stage_id, failed=failed)

    def _stage(self, checklist: Checklist, target: str, request: Request, ctx: Context) -> Outcome:
        now = self._now()
        not_before = now + timedelta(seconds=COOL_OFF_S)
        expires = not_before + timedelta(seconds=COMMIT_WINDOW_S)
        stage_id = self._journal.record(PromotionEvent(
            "staged", checklist.current_mode, target, ctx.actor, "web", ctx.identity.login,
            ctx.action_id, "staged", params=request.params(), not_before=not_before,
            expires_at=expires,
        ))  # fmt: skip
        result: dict[str, object] = {
            "stage_id": stage_id, "from_mode": checklist.current_mode, "to_mode": target,
            "not_before": iso(not_before), "expires_at": iso(expires), "delay_s": COOL_OFF_S,
        }  # fmt: skip
        return Outcome("accepted", "staged", result)

    # --- commit / cancel -------------------------------------------------------------------

    def commit(self, params: dict[str, object], ctx: Context) -> Outcome:
        with self._lock:
            stage = self._journal.stage(str(params["stage_id"]))
            refused = self._commit_refusal(stage, str(params["confirm_mode"]), ctx)
            if refused is not None or stage is None:
                return refused or self._refuse(ctx, "stage_not_found", "unknown stage", None, None)
            checklist = self._evaluate(Request(_opt(stage.params, "paper_profile"),
                                               _opt(stage.params, "script_profile")))  # fmt: skip
            if checklist.current_mode != stage.from_mode:
                return self._refuse(ctx, "target_mismatch", "the profile mode changed since the"
                                    " promotion was staged", checklist.current_mode,
                                    stage.to_mode, stage_id=stage.id)  # fmt: skip
            gated = self._gate(checklist, stage.to_mode, ctx, stage.id)
            outcome = gated or self._apply(checklist, stage.to_mode, stage.id, ctx)
        self._forget()
        return outcome

    def _commit_refusal(self, stage: Stage | None, confirm: str, ctx: Context) -> Outcome | None:
        if stage is None:
            return self._refuse(ctx, "stage_not_found", "unknown stage", None, None)
        now = self._now()
        state = stage.state(now)
        if state in {"applied", "cancelled"}:
            return self._refuse(ctx, "stage_not_pending", f"this promotion was already {state}",
                                stage.from_mode, stage.to_mode, stage_id=stage.id)  # fmt: skip
        if state == "expired":
            return self._refuse(ctx, "stage_expired", "the commit window has passed; stage the"
                                " promotion again", stage.from_mode, stage.to_mode,
                                stage_id=stage.id)  # fmt: skip
        if state == "cooling_off":
            left = int((stage.not_before - now).total_seconds()) + 1
            return self._refuse(ctx, "cool_off", f"the cool-off is still running: commit possible"
                                f" in {left}s", stage.from_mode, stage.to_mode,
                                stage_id=stage.id)  # fmt: skip
        if confirm != stage.to_mode:
            return self._refuse(ctx, "confirm_mismatch", "type the staged target mode to confirm",
                                stage.from_mode, stage.to_mode, stage_id=stage.id)  # fmt: skip
        return None

    def cancel(self, params: dict[str, object], ctx: Context) -> Outcome:
        with self._lock:
            stage = self._journal.stage(str(params["stage_id"]))
            if stage is None:
                return self._refuse(ctx, "stage_not_found", "unknown stage", None, None)
            if not stage.is_open(self._now()):
                return self._refuse(ctx, "stage_not_pending", "this promotion is not pending",
                                    stage.from_mode, stage.to_mode, stage_id=stage.id)  # fmt: skip
            self._journal.record(PromotionEvent(
                "cancelled", stage.from_mode, stage.to_mode, ctx.actor, "web", ctx.identity.login,
                ctx.action_id, "cancelled", stage_id=stage.id))  # fmt: skip
        self._forget()
        return Outcome("done", "cancelled", {"stage_id": stage.id})

    # --- demote ----------------------------------------------------------------------------

    def demote(self, params: dict[str, object], ctx: Context) -> Outcome:
        target = str(params["target"])
        with self._lock:
            current = load_config(self._paths.config).mode
            refused = self._demote_refusal(current, target, ctx)
            if refused is not None:
                return refused
            outcome = self._write(ctx, current, target, None, "demoted")
            if outcome.status == "done":
                cancelled = self._cancel_open_stage(ctx)
                outcome = Outcome("done", "demoted", {**outcome.result,
                                                      "cancelled_stage": cancelled,
                                                      **self._pending_settings()})  # fmt: skip
        self._forget()
        return outcome

    def _demote_refusal(self, current: str, target: str, ctx: Context) -> Outcome | None:
        if target not in DEMOTIONS.get(current, ()):
            return self._refuse(ctx, "not_demotable", f"{current} cannot be demoted to {target}"
                                " on this profile", current, target)  # fmt: skip
        if self._config.mode in LIVE_RUNNING:
            count = self._positions()
            if count:
                return self._refuse(ctx, "positions_open", f"{count} open position(s): close them"
                                    " first (panic); native stops stay at the venue", current,
                                    target)  # fmt: skip
        return None

    def _pending_settings(self) -> dict[str, object]:
        """Review M2: demosi tidak membatalkan dan tidak mempercepat pelonggaran tertunda; hasil
        menyebutnya agar operator tidak mengira demosi = pelonggaran langsung."""
        try:
            ids = [row.id for row in SettingsStore(self._paths.state_db).pending()]
        except sqlite3.Error as exc:
            _log.warning("could not read staged settings: %s", type(exc).__name__)
            return {"pending_settings": None, "warning": "staged settings could not be read"}
        warning = None
        if ids:
            warning = (f"{len(ids)} staged loosening(s) stay pending and keep their due time;"
                       " demoting does not apply or cancel them")  # fmt: skip
        return {"pending_settings": ids, "warning": warning}

    def _cancel_open_stage(self, ctx: Context) -> str | None:
        stage = self._journal.open_stage()
        if stage is None:
            return None
        self._journal.record(PromotionEvent(
            "cancelled", stage.from_mode, stage.to_mode, ctx.actor, "web", ctx.identity.login,
            ctx.action_id, "demoted", stage_id=stage.id))  # fmt: skip
        return stage.id

    # --- tulis + jejak ---------------------------------------------------------------------

    def _apply(
        self, checklist: Checklist, target: str, stage_id: str | None, ctx: Context
    ) -> Outcome:
        outcome = self._write(ctx, checklist.current_mode, target, stage_id, "applied")
        if outcome.status != "done":
            return outcome
        return Outcome("done", "applied", {"stage_id": stage_id, **outcome.result})

    def _write(
        self, ctx: Context, from_mode: str, target: str, stage_id: str | None, event: str
    ) -> Outcome:
        try:
            # Penulis setelan U4a: kunci satu-penulis per profil + penanda guard anti-brick.
            with self._write_lock:
                backup = write_mode(self._paths, target, now=self._now(), web=True)
        except (ConfigError, OSError, UnicodeDecodeError, SettingsWriteError) as exc:
            _log.warning("mode change %s -> %s failed: %s", from_mode, target, exc)
            self._journal.record(PromotionEvent(
                "failed", from_mode, target, ctx.actor, "web", ctx.identity.login, ctx.action_id,
                "config_write_failed", str(exc), stage_id))  # fmt: skip
            return Outcome("failed", "config_write_failed", {}, str(exc)[:300])
        kind = "applied" if event == "applied" else "demoted"
        self._journal.record(PromotionEvent(
            kind, from_mode, target, ctx.actor, "web", ctx.identity.login, ctx.action_id, kind,
            stage_id=stage_id, backup=backup))  # fmt: skip
        _log.warning("mode of %s %s: %s -> %s by %s (restart taos run)", self._paths.name, kind,
                     from_mode, target, ctx.actor)  # fmt: skip
        result: dict[str, object] = {"from_mode": from_mode, "to_mode": target,
                                     "backup": backup, "restart_required": True}  # fmt: skip
        return Outcome("done", kind, result)

    def _refuse(  # noqa: PLR0913 - satu baris jejak penolakan
        self,
        ctx: Context,
        code: str,
        message: str,
        from_mode: str | None,
        to_mode: str | None,
        *,
        failed: tuple[str, ...] = (),
        stage_id: str | None = None,
    ) -> Outcome:
        self._journal.record(PromotionEvent(
            "refused", from_mode, to_mode, ctx.actor, "web", ctx.identity.login, ctx.action_id,
            code, message, stage_id, failed))  # fmt: skip
        return Outcome("refused", code, {}, message[:300])


_MODE_CODES = frozenset({"no_promotion", "target_mismatch", "new_profile_required"})


def _rule(checklist: Checklist, target: str) -> tuple[str, str] | None:
    if checklist.target is None:
        return "no_promotion", checklist.promotion.guidance
    if target != checklist.target:
        message = f"the next mode of this profile is {checklist.target}, not {target}"
        return "target_mismatch", message
    if not checklist.applies_here:
        return "new_profile_required", checklist.promotion.guidance
    return checklist.refusal()


def _opt(params: dict[str, Any] | dict[str, object], key: str) -> str | None:
    value = params.get(key)
    return value if isinstance(value, str) and value else None


def _request(params: dict[str, object]) -> Request:
    """Parameter `ui.promotion` dari dashboard: divalidasi ulang di sini (nama profil)."""
    names = {k: _opt(params, k) for k in ("paper_profile", "script_profile")}
    for value in names.values():
        if value is not None and not _profile_name(value):
            raise ValueError("profile name is not valid")
    return Request(names["paper_profile"], names["script_profile"], params.get("baselines") is True)


def _profile_name(value: str) -> bool:
    return _PROFILE.fullmatch(value) is not None
