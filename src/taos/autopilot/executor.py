"""Eksekusi aksi autopilot lewat eksekutor web yang SAMA dengan operator (A1 §2.5).

Setiap langkah: body divalidasi ulang dengan skema aksi web (`validate`), baris audit `ui_actions`
(`login = autopilot`, `source = autopilot`) dibuka, eksekutor dipanggil dengan `Context` ber-actor
`autopilot`, hasilnya ditutup. Tidak ada jalan pintas ke berkas strategi, config, atau OMS:

- activate -> `strategy-activate` (isi berkas persis, sha256 yang baru dibaca);
- pause -> `strategy-pause`;
- tune -> `strategy-save` (berkas aktif/watch = versi `staged`), lalu untuk strategi aktif
  `strategy-activate` dengan `version_id` + sha256 versi itu (jalur U4b);
- backtest -> `backtest` (job web U3: satu job sekaligus, batas CPU/waktu, percobaan Q1);
- restart di akhir siklus -> `daemon-restart` (U4a, exit 75; lihat `taos.autopilot.restart`).
"""

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from taos.autopilot.validator import Verdict
from taos.skills.loader import SKILL_FILE
from taos.tailnet.whois import TailnetIdentity
from taos.webactions.schema import ValidationError, validate
from taos.webactions.service import Context, Executor, Refused
from taos.webactions.store import ActionStore, Outcome, Who

_log = logging.getLogger("taos.autopilot")
ACTOR = "autopilot"
WHO = Who(ACTOR, None, None, None)
IDENTITY = TailnetIdentity(ACTOR, "TAOS autopilot", None, None, ())

ExecVerdict = Literal["applied", "rejected", "failed"]


@dataclass(frozen=True)
class Executed:
    verdict: ExecVerdict
    detail: str
    result: Mapping[str, object]


@dataclass(frozen=True)
class Step:
    name: str
    body: dict[str, object]


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AutopilotExecutor:
    def __init__(
        self,
        profile: str,
        skills: Path,
        store: ActionStore,
        executors: Mapping[str, Executor],
        *,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._profile = profile
        self._skills = skills
        self._store = store
        self._executors = dict(executors)
        self._clock = clock

    def run(self, verdict: Verdict, key: str) -> Executed:
        """`key` = awalan idempotensi unik per aksi siklus (mis. `ap-<cycle>-1`)."""
        name = verdict.strategy or ""
        if verdict.action == "pause":
            return self._step(Step("strategy-pause", {"strategy": name}), f"{key}-p", verdict)
        if verdict.action == "activate":
            body: dict[str, object] = {"strategy": name, "sha256": self._sha(name),
                                       "confirm": self._profile}  # fmt: skip
            return self._step(Step("strategy-activate", body), f"{key}-a", verdict)
        if verdict.action == "tune":
            return self._tune(verdict, key)
        if verdict.action == "backtest":
            return self._step(Step("backtest", self._backtest(verdict)), f"{key}-b", verdict)
        return Executed("rejected", f"{verdict.action} has no executor", {})

    def restart(self, key: str, reason: str) -> Executed:
        """`daemon-restart` web (U4a) dengan actor `autopilot`; konfirmasi = nama profil."""
        verdict = Verdict("restart", True, "ok", "", reason=reason)
        step = Step("daemon-restart", {"confirm": self._profile})
        return self._step(step, key, verdict)

    def _sha(self, name: str) -> str:
        try:
            return hashlib.sha256((self._skills / name / SKILL_FILE).read_bytes()).hexdigest()
        except OSError:
            return "0" * 64  # strategi hilang: eksekutor menolak (sha_mismatch/unknown_strategy)

    def _tune(self, verdict: Verdict, key: str) -> Executed:
        name = verdict.strategy or ""
        body: dict[str, object] = {"strategy": name, "content": verdict.content or "",
                                   "base_sha256": self._sha(name)}  # fmt: skip
        saved = self._step(Step("strategy-save", body), f"{key}-s", verdict)
        if saved.verdict != "applied" or saved.result.get("mode") != "staged":
            return saved
        if saved.result.get("status") != "active":
            return Executed("applied", "saved as a staged version (strategy is not active)",
                            saved.result)  # fmt: skip
        body = {"strategy": name, "sha256": saved.result.get("sha256"),
                "version_id": saved.result.get("version_id"), "confirm": self._profile}  # fmt: skip
        activated = self._step(Step("strategy-activate", body), f"{key}-a", verdict)
        if activated.verdict != "applied":
            detail = f"version {saved.result.get('version_id')} staged, activation: "
            return Executed(activated.verdict, detail + activated.detail, saved.result)
        return activated

    def _backtest(self, verdict: Verdict) -> dict[str, object]:
        days = int(str(verdict.params.get("days")))
        mode = str(verdict.params.get("mode"))
        end = self._clock().astimezone(UTC).date()
        body: dict[str, object] = {"strategy": verdict.strategy, "mode": mode,
                                   "from": (end - timedelta(days=days)).isoformat(),
                                   "to": end.isoformat()}  # fmt: skip
        if mode == "walkforward":
            body |= {"train": f"{days // 2}d", "test": f"{max(days // 6, 1)}d"}
            grid = verdict.params.get("grid")
            if isinstance(grid, list):
                body["grid"] = list(grid)  # pyright: ignore[reportUnknownArgumentType]
        return body

    def _step(self, step: Step, key: str, verdict: Verdict) -> Executed:
        key = key[:64].ljust(16, "0")  # kunci idempotensi web: [A-Za-z0-9_-]{16,64}
        body = {**step.body, "idempotency_key": key}
        try:
            validated = validate(step.name, body, self._profile)
        except ValidationError as exc:
            return Executed("rejected", f"{step.name}: {exc.code}: {exc.message}", {})
        fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode())
        begun = self._store.begin(step.name, WHO, key, fingerprint.hexdigest(), source="autopilot")
        if begun.kind != "new":
            return Executed("rejected", f"{step.name}: duplicate autopilot step {key}", {})
        ctx = Context(self._profile, begun.action_id, WHO, IDENTITY, verdict.reason, "autopilot")
        outcome = self._call(step.name, validated.params, ctx)
        self._store.finish(begun.action_id, outcome)
        _log.warning("autopilot %s %s: %s %s", step.name, verdict.strategy, outcome.status,
                     outcome.result_code)  # fmt: skip
        if outcome.status in {"done", "accepted"}:
            return Executed("applied", f"{step.name}: {outcome.result_code}", outcome.result)
        kind: ExecVerdict = "rejected" if outcome.status == "refused" else "failed"
        return Executed(kind, f"{step.name}: {outcome.result_code}: {outcome.detail or ''}"[:300],
                        outcome.result)  # fmt: skip

    def _call(self, name: str, params: dict[str, object], ctx: Context) -> Outcome:
        executor = self._executors.get(name)
        try:
            if executor is None:
                raise Refused("unavailable", f"{name} is not offered by this daemon")
            return executor(params, ctx)
        except Refused as exc:
            return Outcome("refused", exc.result_code, {}, exc.message)
        except Exception as exc:
            _log.exception("autopilot step %s failed", name)
            return Outcome("failed", "internal", {}, type(exc).__name__)
