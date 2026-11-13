"""Satu siklus autopilot (A1 §2): pra-syarat -> bukti -> satu panggilan LLM -> validator ->
eksekutor web -> catatan + laporan. Semua keputusan tercatat di `autopilot_decisions`.

Urutan pagar: state harus `on` (dibaca ulang sebelum setiap aksi: operator yang mematikan di tengah
siklus menghentikan sisa aksi), pra-syarat kesehatan (gagal = `halted` + Telegram + audit), JSON
model yang cacat = tidak ada aksi, validator per aksi, lalu eksekutor yang sama dengan web.
"""

import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from taos.autopilot.decision import DecisionError, parse_decision
from taos.autopilot.evidence import build_evidence
from taos.autopilot.executor import WHO, AutopilotExecutor, Executed
from taos.autopilot.gather import Significance, gather
from taos.autopilot.preconditions import Gate, Health, check
from taos.autopilot.prompt import MAX_TOKENS, SYSTEM, prompt_sha, user_message
from taos.autopilot.restart import RestartDeps, needs_restart, restart_once
from taos.autopilot.store import AutopilotStore, Decision
from taos.autopilot.validator import Verdict, validate_all
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.llm.types import Message, ModelClient
from taos.webactions.store import ActionStore, Outcome

_log = logging.getLogger("taos.autopilot")
Notify = Callable[[str, str], None]  # (level errors|trades, teks)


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
    try:
        gate = check(deps.health(), deps.config.autopilot)
    except Exception as exc:  # fakta kesehatan tak terbaca = tidak aman untuk bertindak
        _log.exception("autopilot health probe failed")
        gate = Gate("skip", "health_unknown", type(exc).__name__)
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
    deps.notify("errors", f"⛔ Autopilot halted on {deps.paths.name}: {reason}. Only the operator"
                " can turn it on again (web settings or config.yaml).")  # fmt: skip
    return f"halted: {gate.code}"


def _audit(audit: ActionStore, action: str, key: str, detail: str) -> None:
    begun = audit.begin(action, WHO, key, key, source="autopilot")
    if begun.kind == "new":
        audit.finish(begun.action_id, Outcome("done", "halted", {}, detail))


def _decide(deps: CycleDeps, cycle: str) -> str:
    found = gather(deps.paths, deps.config, deps.store, deps.significance, deps.clock())
    evidence = build_evidence(found.facts, deps.config.risk, found.data, found.previous)
    message = user_message(evidence)
    call = _ask(deps, cycle, message)
    if call is None:
        return "skipped: llm_error"
    try:
        decision = parse_decision(call.text)
    except DecisionError as exc:
        deps.store.record(Decision(cycle, "invalid_output", "rejected", detail=str(exc)[:300],
                                   llm_model=call.model, prompt_sha=call.sha))  # fmt: skip
        deps.notify("trades", f"Autopilot {deps.paths.name}: model output refused ({exc}); no"
                    " action taken.")  # fmt: skip
        return "no actions: invalid model output"
    verdicts = validate_all(decision.proposals, found.facts)
    applied = [_apply(deps, cycle, i, v, call) for i, v in enumerate(verdicts, 1)]
    lines = [line for line, _done in applied]
    if needs_restart(done for _line, done in applied):
        # Sesudah SEMUA keputusan tercatat; satu kali per siklus apa pun jumlah aksinya.
        lines.append(_restart(deps, cycle, applied))
    _report(deps, decision.summary, verdicts, lines)
    return f"{len(verdicts)} proposal(s): " + "; ".join(lines)[:400]


def _restart(deps: CycleDeps, cycle: str, applied: list[tuple[str, Executed | None]]) -> str:
    why = "apply " + ", ".join(
        line for line, done in applied if done is not None and done.result.get("restart_required")
    )
    found = RestartDeps(deps.store, deps.executor, deps.health, deps.clock)
    return restart_once(found, cycle, why[:300])


def _ask(deps: CycleDeps, cycle: str, message: str) -> _Call | None:
    sha = prompt_sha(SYSTEM, message)
    try:
        result = deps.model.complete(system=SYSTEM, messages=(Message("user", message),),
                                     max_tokens=MAX_TOKENS)  # fmt: skip
    except Exception as exc:
        _log.warning("autopilot LLM call failed: %s", type(exc).__name__)
        deps.store.record(Decision(cycle, "skip", "skipped", detail=f"llm_error: "
                                   f"{type(exc).__name__}", prompt_sha=sha))  # fmt: skip
        return None
    return _Call(result.response.content, result.model, sha)


def _apply(
    deps: CycleDeps, cycle: str, index: int, verdict: Verdict, call: _Call
) -> tuple[str, Executed | None]:
    base = Decision(cycle, verdict.action, "rejected", verdict.strategy, dict(verdict.params),
                    verdict.reason, None, call.model, call.sha)  # fmt: skip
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
    _record(deps, base, done.verdict, done.detail)
    return f"{verdict.action} {verdict.strategy or ''} {done.verdict}".strip(), done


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
