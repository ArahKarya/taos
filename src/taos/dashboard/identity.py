"""Identitas dan hak aksi per permintaan (U3, B60).

Mode `tailnet`: peer socket diresolusikan lewat `whois` tailscaled (cache 30 s). Aksi tulis hanya
untuk login di `dashboard.operators` (+ node di `operator_nodes` bila diisi), node tanpa tag, dan
hanya bila dashboard benar-benar terpisah hak dari daemon (`taos.privsep.separated`). Kegagalan
apa pun = tanpa aksi tulis (fail closed); hak BACA tidak berubah (aturan U1).

Mode `token`: aksi tulis mati di U3, tanpa pengecualian.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from taos.config.profile import ProfileError, profile_paths
from taos.privsep import separated
from taos.tailnet.policy import operator_refusal
from taos.tailnet.whois import TailnetIdentity, WhoisCache, WhoisError

PRIVSEP_TTL_S = 60.0


@dataclass(frozen=True)
class Actor:
    peer: str
    identity: TailnetIdentity | None
    can_act: bool
    reason: str | None

    def json(self) -> dict[str, object] | None:
        found = self.identity
        if found is None:
            return None
        return {
            "login": found.login, "display_name": found.display_name, "node": found.node,
            "node_id": found.node_id, "tags": list(found.tags), "source": "tailscale_whois",
        }  # fmt: skip

    @property
    def login(self) -> str | None:
        return self.identity.login if self.identity is not None else None


@dataclass
class PrivsepCache:
    """Hasil cek pemisahan hak semua profil yang dilayani, di-cache 60 s."""

    profiles: tuple[str, ...]
    check: Callable[[str], str | None] | None = None
    clock: Callable[[], float] = time.monotonic
    _value: tuple[float, str | None] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def reason(self) -> str | None:
        with self._lock:
            if self._value is not None and self.clock() - self._value[0] < PRIVSEP_TTL_S:
                return self._value[1]
            found = next((r for r in map(self._one, self.profiles) if r), None)
            self._value = (self.clock(), found)
            return found

    def _one(self, name: str) -> str | None:
        if self.check is not None:
            return self.check(name)
        try:
            return separated(profile_paths(name))
        except ProfileError:
            return "profile directory is not valid"


@dataclass(frozen=True)
class IdentityPolicy:
    operators: tuple[str, ...] = ()
    operator_nodes: tuple[str, ...] = ()
    whois: WhoisCache | None = None
    privsep: PrivsepCache | None = None


def resolve_actor(policy: IdentityPolicy, *, tailnet: bool, peer: str, port: int) -> Actor:
    if not tailnet:
        return Actor(peer, None, can_act=False, reason="token_mode")
    identity: TailnetIdentity | None = None
    if policy.whois is not None:
        try:
            identity = policy.whois.resolve(peer, port)
        except WhoisError:
            identity = None
    reason = _refusal(policy, identity)
    return Actor(peer, identity, can_act=reason is None, reason=reason)


def _refusal(policy: IdentityPolicy, identity: TailnetIdentity | None) -> str | None:
    privsep = policy.privsep.reason() if policy.privsep is not None else "no privsep check"
    if privsep is not None:
        return "not_privilege_separated"
    if identity is None:
        return "identity_unavailable"
    if identity.tags:
        return "tagged_node"
    return operator_refusal(policy.operators, policy.operator_nodes, identity)
