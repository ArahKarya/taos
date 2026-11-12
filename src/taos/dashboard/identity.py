"""Identitas dan hak aksi per permintaan (U3, B60).

Mode `tailnet`: peer socket diresolusikan lewat `whois` tailscaled (cache 30 s). Aksi tulis hanya
untuk login di `dashboard.operators` (+ node di `operator_nodes` bila diisi), node tanpa tag, dan
hanya bila dashboard benar-benar terpisah hak dari daemon (`taos.privsep.separated`). Kegagalan
apa pun = tanpa aksi tulis (fail closed); hak BACA tidak berubah (aturan U1).

Peer lokal (loopback, atau alamat yang sama dengan alamat socket dashboard sendiri = proses di
Pi itu sendiri) tidak pernah boleh menulis, juga dengan `trust_loopback` (review U3 L2): whois
alamat Pi sendiri menjawab identitas node Pi, bukan manusia di depan browser.

Mode `token`: aksi tulis mati di U3, tanpa pengecualian.
"""

import ipaddress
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


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        found = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(found, ipaddress.IPv6Address) and found.ipv4_mapped is not None:
        return found.ipv4_mapped
    return found


def is_local_peer(peer: str, local: str | None) -> bool:
    """Loopback, sama dengan alamat socket lokal, atau tak terbaca (fail closed) = peer lokal."""
    address = _ip(peer)
    if address is None or address.is_loopback or address.is_unspecified:
        return True
    return local is not None and address == _ip(local)


type LocalPeerCheck = Callable[[str, str | None], bool]


@dataclass(frozen=True)
class IdentityPolicy:
    operators: tuple[str, ...] = ()
    operator_nodes: tuple[str, ...] = ()
    whois: WhoisCache | None = None
    privsep: PrivsepCache | None = None
    # Seam test saja (test HTTP selalu datang dari 127.0.0.1); tidak pernah dari config.
    local_peer: LocalPeerCheck = is_local_peer


def resolve_actor(  # noqa: PLR0913 - konteks koneksi
    policy: IdentityPolicy,
    *,
    tailnet: bool,
    peer: str,
    port: int,
    local: str | None = None,
    write: bool = False,
) -> Actor:
    """`write=True` (permintaan aksi): identitas whois paling tua 10 s, bukan 30 s."""
    if not tailnet:
        return Actor(peer, None, can_act=False, reason="token_mode")
    if policy.local_peer(peer, local):
        return Actor(peer, None, can_act=False, reason="local_peer")
    identity: TailnetIdentity | None = None
    if policy.whois is not None:
        try:
            identity = policy.whois.resolve(peer, port, write=write)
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
