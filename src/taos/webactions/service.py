"""Pintu aksi web di daemon: `ui.action` dan `ui.refusal` di socket UI (U3, B60).

Daemon TIDAK mempercayai dashboard: identitas diperiksa ulang terhadap config daemon sendiri
(`dashboard.auth: tailnet`, `operators`, `operator_nodes`), body divalidasi ulang dengan skema
yang sama, batas laju lapis kedua (2x batas dashboard), idempotensi di `ui_actions`. Setiap aksi
yang sampai ke sini tercatat (berhasil, ditolak, atau gagal).
"""

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

from taos.config.schema import TaosConfig
from taos.tailnet.policy import operator_refusal
from taos.tailnet.whois import TailnetIdentity
from taos.webactions.schema import RateLimiter, Validated, ValidationError, validate
from taos.webactions.store import ActionStore, Begun, Outcome, Who

_log = logging.getLogger("taos.webactions")
Handler = Callable[[dict[str, object]], object]


class Refused(Exception):  # noqa: N818 - hasil normal aturan, bukan kegagalan
    """Aturan menolak aksi; tidak ada yang berubah."""

    def __init__(self, result_code: str, message: str) -> None:
        super().__init__(message)
        self.result_code = result_code
        self.message = message


@dataclass(frozen=True)
class Context:
    profile: str
    action_id: str
    who: Who
    identity: TailnetIdentity
    reason: str | None
    # A1 (B66): aksi autopilot memakai eksekutor yang sama, tetapi BUKAN operator.
    source: Literal["web", "autopilot"] = "web"

    @property
    def actor(self) -> str:
        """Actor journal: awalan `operator` wajib agar kill switch boleh dimatikan (killswitch).
        Autopilot tidak pernah mendapat awalan itu."""
        if self.source == "autopilot":
            return "autopilot"
        return f"operator:web:{self.identity.login}"


Executor = Callable[[dict[str, object], Context], Outcome]


class ActionService:
    def __init__(
        self,
        profile: str,
        config: TaosConfig,
        store: ActionStore,
        executors: Mapping[str, Executor],
        *,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._profile = profile
        self._config = config
        self._store = store
        self._executors = dict(executors)
        self._limiter = limiter or RateLimiter(factor=2)

    def handlers(self) -> dict[str, Handler]:
        return {"ui.action": self.action, "ui.refusal": self.refusal}

    # --- ui.action -------------------------------------------------------------------------

    def action(self, params: dict[str, object]) -> dict[str, object]:
        name = _str(params.get("action"))
        identity = _identity(params.get("identity"))
        who = _who(identity, params.get("peer"))
        body = _body(params.get("body"))
        try:
            validated = validate(name, body, self._profile)
        except ValidationError as exc:
            return self._refuse(name, who, exc.code, exc.message)
        refusal = self._identity_refusal(identity)
        if refusal is not None or identity is None:
            code = refusal or "identity_unavailable"
            return self._refuse(name, who, code, "this identity may not perform actions")
        retry = self._limiter.allow(identity.login, validated.spec.klass)
        if retry is not None:
            return self._refuse(name, who, "rate_limited", f"try again in {retry}s")
        return self._run(validated, who, identity)

    def _identity_refusal(self, identity: TailnetIdentity | None) -> str | None:
        settings = self._config.dashboard
        if settings.auth != "tailnet":
            return "token_mode"
        if identity is None:
            return "identity_unavailable"
        if identity.tags:
            return "tagged_node"
        return operator_refusal(settings.operators, settings.operator_nodes, identity)

    def _run(self, validated: Validated, who: Who, identity: TailnetIdentity) -> dict[str, object]:
        name = validated.spec.name
        begun = self._store.begin(name, who, validated.idempotency_key, _fingerprint(validated))
        if begun.kind != "new":
            return _replayed(begun)
        ctx = Context(self._profile, begun.action_id, who, identity, validated.reason)
        executor = self._executors.get(name)
        try:
            if executor is None:
                raise Refused("unavailable", "this daemon does not offer this action")
            outcome = executor(validated.params, ctx)
        except Refused as exc:
            outcome = Outcome("refused", exc.result_code, {}, exc.message)
        except Exception as exc:
            _log.exception("web action %s failed", name)
            outcome = Outcome("failed", "internal", {}, type(exc).__name__)
        if validated.reason is not None and outcome.detail is None:
            outcome = Outcome(outcome.status, outcome.result_code, outcome.result, validated.reason)
        self._store.finish(begun.action_id, outcome)
        _log.warning("web action %s by %s: %s %s", name, identity.login, outcome.status,
                     outcome.result_code)  # fmt: skip
        return _reply(begun.action_id, outcome, replayed=False)

    def _refuse(self, name: str, who: Who, code: str, message: str) -> dict[str, object]:
        action_id = self._store.refusal(name or "-", who, code, message, origin="daemon")
        _log.warning("web action %s refused (%s) for %s", name or "-", code, who.login or "-")
        return _reply(action_id, Outcome("refused", code, {}, message), replayed=False)

    # --- ui.refusal ------------------------------------------------------------------------

    def refusal(self, params: dict[str, object]) -> dict[str, object]:
        """Penolakan yang diputuskan dashboard (Origin, header, identitas, ...): hanya dicatat."""
        who = _who(_identity(params.get("identity")), params.get("peer"))
        code = _str(params.get("result_code"))[:64] or "refused"
        detail = params.get("detail")
        action_id = self._store.refusal(_str(params.get("action"))[:64] or "-", who, code,
                                        detail if isinstance(detail, str) else None)  # fmt: skip
        return {"action_id": action_id, "recorded": True}


def _fingerprint(validated: Validated) -> str:
    payload = {"a": validated.spec.name, "p": validated.params, "r": validated.reason}
    raw = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def _replayed(begun: Begun) -> dict[str, object]:
    if begun.kind == "conflict":
        outcome = Outcome("refused", "idempotency_conflict",
                          {}, "this idempotency_key was used for a different request")  # fmt: skip
        return _reply(begun.action_id, outcome, replayed=False)
    if begun.kind == "in_progress" or begun.outcome is None:
        outcome = Outcome("refused", "in_progress", {}, "this action is still running")
        return _reply(begun.action_id, outcome, replayed=False)
    return _reply(begun.action_id, begun.outcome, replayed=True)


def _reply(action_id: str | None, outcome: Outcome, *, replayed: bool) -> dict[str, object]:
    return {
        "action_id": action_id, "status": outcome.status, "result_code": outcome.result_code,
        "result": outcome.result, "replayed": replayed, "message": outcome.detail,
    }  # fmt: skip


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _body(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("body must be an object")
    return {str(k): v for k, v in cast("dict[object, object]", value).items()}


def _identity(value: object) -> TailnetIdentity | None:
    if not isinstance(value, dict):
        return None
    data = cast("dict[str, Any]", value)
    login = data.get("login")
    if not isinstance(login, str) or not login:
        return None
    tags = data.get("tags")
    tag_list = cast("list[object]", tags) if isinstance(tags, list) else []

    def opt(key: str) -> str | None:
        found = data.get(key)
        return found[:256] if isinstance(found, str) and found else None

    return TailnetIdentity(login[:128], opt("display_name"), opt("node"), opt("node_id"),
                           tuple(str(t)[:64] for t in tag_list[:32]))  # fmt: skip


def _who(identity: TailnetIdentity | None, peer: object) -> Who:
    address = peer[:64] if isinstance(peer, str) else None
    if identity is None:
        return Who(None, None, None, address)
    return Who(identity.login, identity.node, identity.node_id, address)
