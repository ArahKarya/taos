"""Satu siklus autopilot (A1 §2): pra-syarat -> bukti -> satu panggilan LLM -> validator ->
eksekutor web -> catatan + laporan. Semua keputusan tercatat di `autopilot_decisions`.

Urutan pagar: state harus `on` (dibaca ulang sebelum setiap aksi: operator yang mematikan di tengah
siklus menghentikan sisa aksi), blok `autopilot` di config.yaml yang lebih ketat berlaku tanpa
restart, pra-syarat kesehatan (gagal = `halted` + Telegram + audit), JSON model yang cacat = tidak
ada aksi, validator per aksi, kill switch/rekonsiliasi diperiksa ulang sebelum SETIAP eksekusi,
lalu eksekutor yang sama dengan web. Galat tak terduga di mana pun = baris `skip`
(`cycle_error`) + notifikasi; siklus berikutnya tetap jalan.
"""

import logging
import secrets
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal

from taos.autopilot.decision import DecisionError, parse_decision
from taos.autopilot.evidence import build_evidence
from taos.autopilot.executor import WHO, AutopilotExecutor, Executed
from taos.autopilot.gather import Significance, gather
from taos.autopilot.live_config import tighter
from taos.autopilot.preconditions import Gate, Health, check, urgent
from taos.autopilot.prompt import MAX_TOKENS, SYSTEM, prompt_sha, user_message
from taos.autopilot.restart import RestartDeps, needs_restart, restart_once
from taos.autopilot.store import AutopilotStore, Decision
from taos.autopilot.validator import Facts, Verdict, validate_all
from taos.autopilot.view import DISABLED
from taos.config.autopilot_schema import AutopilotConfig
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.llm.types import Message, ModelClient
from taos.obs import activity
from taos.obs.activity import Span
from taos.webactions.store import ActionStore, Outcome

_log = logging.getLogger("taos.autopilot")
Notify = Callable[[str, str], None]  # (level errors|trades, teks)
STAGES = ("preconditions", "evidence", "llm", "validate", "execute")


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class CycleDeps:
    paths: ProfilePaths
    config: TaosConfig
    store: AutopilotStore
    audit: ActionStore
    executor: AutopilotExecutor
    model: ModelClient
    health: Callable[[], Health]
    significance: Significance
    notify: Notify
    clock: Callable[[], datetime] = _utcnow
    # Blok `autopilot` di config.yaml sekarang (None = tak terbaca: pakai config yang berjalan).
    file_config: Callable[[], AutopilotConfig | None] = lambda: None
    # Fee venue paper profil (dari `backtest.fees`, di luar paket autopilot): lantai biaya bukti
    # anti-overfitting. None = pakai bawaan konservatif `gather.FALLBACK_FEE_BPS`.
    min_fee_bps: Decimal | None = None


@dataclass(frozen=True)
class _Call:
    text: str
    model: str
    sha: str


def new_cycle_id(slot: datetime) -> str:
    return f"ap-{slot.astimezone(UTC):%Y%m%dT%H%M}-{secrets.token_hex(3)}"


def run_cycle(deps: CycleDeps, slot: datetime) -> str:
    cycle = new_cycle_id(slot)
    state = deps.store.state()
    if state is None or state.state != "on":
        return f"autopilot is {state.state if state else 'off'}; cycle not run"
    deps = _live(deps)
    if not deps.config.autopilot.enabled:
        deps.store.set_state("off", DISABLED)
        detail = "autopilot_off: autopilot.enabled is false in config.yaml"
        deps.store.record(Decision(cycle, "off", "applied", detail=detail))
        return "autopilot is off: disabled in config.yaml; cycle not run"
    try:
        return _gated(deps, cycle)
    except Exception as exc:  # satu siklus rusak tidak boleh mematikan job (review H1)
        return _crashed(deps, cycle, exc)


def _live(deps: CycleDeps) -> CycleDeps:
    try:
        found = deps.file_config()
    except Exception:  # berkas tak terbaca: config yang berjalan tetap berlaku
        _log.exception("autopilot could not re-read config.yaml")
        found = None
    live = tighter(deps.config.autopilot, found)
    return replace(deps, config=deps.config.model_copy(update={"autopilot": live}))


def _crashed(deps: CycleDeps, cycle: str, exc: Exception) -> str:
    _log.exception("autopilot cycle %s failed", cycle)
    detail = f"cycle_error: {type(exc).__name__}"
    try:
        deps.store.record(Decision(cycle, "skip", "skipped", detail=detail))
    finally:
        deps.notify("errors", f"⚠️ Autopilot {deps.paths.name}: cycle failed ({detail}); no further"
                    " action this cycle. See the daemon log.")  # fmt: skip
    return "skipped: cycle_error"


def _gated(deps: CycleDeps, cycle: str) -> str:
    with _stage("preconditions", cycle) as stage:
        try:
            gate = check(deps.health(), deps.config.autopilot)
        except Exception as exc:  # fakta kesehatan tak terbaca = tidak aman untuk bertindak
            _log.exception("autopilot health probe failed")
            gate = Gate("skip", "health_unknown", type(exc).__name__)
        stage.status = gate.kind
        stage.note(code=gate.code)
    if gate.kind == "halt":
        return halt(deps, cycle, gate)
    if gate.kind == "skip":
        deps.store.record(Decision(cycle, "skip", "skipped", detail=f"{gate.code}: {gate.detail}"))
        return f"skipped: {gate.code}"
    return _decide(deps, cycle)


def halt(deps: CycleDeps, cycle: str, gate: Gate) -> str:
    """`halted` + alasan, audit (`autopilot_decisions` + `ui_actions`), notifikasi Telegram."""
    reason = f"{gate.code}: {gate.detail}"
    deps.store.set_state("halted", reason)
    deps.store.record(Decision(cycle, "halt", "applied", detail=reason))
    _audit(deps.audit, "autopilot-halt", f"{cycle}-halt", reason)
    _log.warning("autopilot halted on %s: %s", deps.paths.name, reason)
    deps.notify("errors", f"⛔ Autopilot halted on {deps.paths.name}: {reason}. Only the operator"
                " can turn it on again: in web settings set autopilot.enabled to false, apply, then"
                " to true (a loosening: staged 30 min on a running profile) and restart the daemon;"
                " or edit config.yaml in a shell and restart.")  # fmt: skip
    return f"halted: {gate.code}"


def _audit(audit: ActionStore, action: str, key: str, detail: str) -> None:
    begun = audit.begin(action, WHO, key, key, source="autopilot")
    if begun.kind == "new":
        audit.finish(begun.action_id, Outcome("done", "halted", {}, detail))


def _decide(deps: CycleDeps, cycle: str) -> str:
    with _stage("evidence", cycle) as stage:
        found = gather(
            deps.paths,
            deps.config,
            deps.store,
            deps.significance,
            deps.clock(),
            min_fee_bps=deps.min_fee_bps,
        )
        evidence = build_evidence(found.facts, deps.config.risk, found.data, found.previous)
        message = user_message(evidence)
        stage.note(count=len(found.facts.strategies))
    with _stage("llm", cycle) as stage:
        call = _ask(deps, cycle, message)
        stage.status = "ok" if call is not None else "llm_error"
    if call is None:
        return "skipped: llm_error"
    with _stage("validate", cycle) as stage:
        try:
            decision = parse_decision(call.text)
        except DecisionError as exc:
            stage.status = "invalid_output"
            deps.store.record(Decision(cycle, "invalid_output", "rejected", detail=str(exc)[:300],
                                       llm_model=call.model, prompt_sha=call.sha))  # fmt: skip
            deps.notify("trades", f"Autopilot {deps.paths.name}: model output refused ({exc});"
                        " no action taken.")  # fmt: skip
            return "no actions: invalid model output"
        verdicts = validate_all(decision.proposals, found.facts)
        stage.note(count=len(verdicts))
    with _stage("execute", cycle) as stage:
        applied = _apply_all(deps, cycle, verdicts, call, found.facts)
        lines = [line for line, _done in applied]
        if needs_restart(done for _line, done in applied):
            # Sesudah SEMUA keputusan tercatat; satu kali per siklus apa pun jumlah aksinya.
            lines.append(_restart(deps, cycle, applied))
        stage.note(count=sum(1 for _line, done in applied if done is not None))
    _report(deps, decision.summary, verdicts, lines)
    return f"{len(verdicts)} proposal(s): " + "; ".join(lines)[:400]


def _stage(name: str, cycle: str) -> AbstractContextManager[Span]:
    """Monitor Live: satu tahap siklus (prasyarat, bukti, LLM, validasi, eksekusi) = satu span."""
    return activity.span("autopilot", name, cycle=cycle, stage=STAGES.index(name) + 1)


def _restart(deps: CycleDeps, cycle: str, applied: list[tuple[str, Executed | None]]) -> str:
    why = "apply " + ", ".join(
        line for line, done in applied if done is not None and done.result.get("restart_required")
    )
    found = RestartDeps(deps.store, deps.executor, deps.health, deps.clock)
    return restart_once(found, cycle, why[:300])


def _ask(deps: CycleDeps, cycle: str, message: str) -> _Call | None:
    sha = prompt_sha(SYSTEM, message)
    try:
        with activity.task("autopilot"):
            result = deps.model.complete(system=SYSTEM, messages=(Message("user", message),),
                                         max_tokens=MAX_TOKENS)  # fmt: skip
    except Exception as exc:
        _log.warning("autopilot LLM call failed: %s", type(exc).__name__)
        deps.store.record(Decision(cycle, "skip", "skipped", detail=f"llm_error: "
                                   f"{type(exc).__name__}", prompt_sha=sha))  # fmt: skip
        return None
    return _Call(result.response.content, result.model, sha)


def _apply_all(
    deps: CycleDeps, cycle: str, verdicts: tuple[Verdict, ...], call: _Call, facts: Facts
) -> list[tuple[str, Executed | None]]:
    """Kill switch/panic/rekonsiliasi diperiksa sebelum setiap eksekusi; gagal = sisa dilewati."""
    out: list[tuple[str, Executed | None]] = []
    stopped: str | None = None
    for index, verdict in enumerate(verdicts, 1):
        if stopped is None and verdict.ok and verdict.action != "hold":
            stopped = _urgent(deps)
        if stopped is not None and verdict.ok and verdict.action != "hold":
            _record(deps, _base(cycle, verdict, call), "skipped", f"health_changed: {stopped}")
            out.append((f"{verdict.action} skipped (health changed)", None))
            continue
        if verdict.ok and verdict.action == "tune":
            _anchor(deps, facts, verdict.strategy)
        out.append(_apply(deps, cycle, index, verdict, call))
    return out


def _urgent(deps: CycleDeps) -> str | None:
    try:
        return urgent(deps.health())
    except Exception as exc:  # tak terbaca = tidak aman untuk bertindak
        return f"health unknown ({type(exc).__name__})"


def _anchor(deps: CycleDeps, facts: Facts, name: str | None) -> None:
    """Tune pertama tanpa versi operator: teks sekarang jadi baseline tetap (review M1)."""
    view = facts.strategies.get(name or "")
    if view is not None and view.baseline is None:
        deps.store.ensure_baseline(view.name, view.text)


def _base(cycle: str, verdict: Verdict, call: _Call) -> Decision:
    return Decision(cycle, verdict.action, "rejected", verdict.strategy, dict(verdict.params),
                    verdict.reason, None, call.model, call.sha)  # fmt: skip


def _apply(
    deps: CycleDeps, cycle: str, index: int, verdict: Verdict, call: _Call
) -> tuple[str, Executed | None]:
    base = _base(cycle, verdict, call)
    if not verdict.ok:
        _record(deps, base, "rejected", f"{verdict.code}: {verdict.detail}")
        return f"{verdict.action} rejected ({verdict.code})", None
    if verdict.action == "hold":
        _record(deps, base, "skipped", "hold")
        return "hold", None
    state = deps.store.state()
    if state is None or state.state != "on":
        _record(deps, base, "skipped", "autopilot was turned off during the cycle")
        return f"{verdict.action} skipped (autopilot off)", None
    done = deps.executor.run(verdict, f"{cycle}-{index}")
    # Advisori gerbang overfitting (kode di depan) ikut tercatat di jurnal dan ringkasan.
    note = verdict.detail
    _record(deps, base, done.verdict, f"{note}; {done.detail}" if note else done.detail)
    tail = f" ({note.split(':', 1)[0]} advisory)" if note else ""
    return f"{verdict.action} {verdict.strategy or ''} {done.verdict}".strip() + tail, done


def _record(deps: CycleDeps, base: Decision, verdict: str, detail: str) -> None:
    deps.store.record(Decision(base.cycle_id, base.action, verdict, base.strategy, base.params,
                               base.reason, detail[:300], base.llm_model,
                               base.prompt_sha))  # fmt: skip


def _report(deps: CycleDeps, summary: str, verdicts: tuple[Verdict, ...], lines: list[str]) -> None:
    """Telegram hanya bila ada aksi atau penolakan (hold saja = diam)."""
    if all(v.ok and v.action == "hold" for v in verdicts):
        return
    text = "\n".join([f"🤖 Autopilot {deps.paths.name}:", *(f"• {line}" for line in lines),
                      f"Summary: {_printable(summary)}"[:700]])  # fmt: skip
    deps.notify("trades", text)


def _printable(text: str) -> str:
    return "".join(c for c in text if c.isprintable())
