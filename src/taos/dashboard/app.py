"""Konfigurasi runtime dashboard: profil, autentikator, batas koneksi, dan jam."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from taos.dashboard.api import OverviewCache
from taos.dashboard.auth import Authenticator, load_tokens
from taos.dashboard.collect import CollectOptions, collect_profile
from taos.dashboard.daemon import DaemonActions, DaemonReader
from taos.dashboard.identity import (
    Actor,
    IdentityPolicy,
    LocalPeerCheck,
    PrivsepCache,
    is_local_peer,
    resolve_actor,
)
from taos.dashboard.readonly import DEFAULT_TIMEOUT_S
from taos.dashboard.static import WebApp
from taos.dashboard.stream import StreamSettings
from taos.dashboard.tls import TlsProvider
from taos.dashboard.views import ProfileView
from taos.tailnet.whois import DEFAULT_SOCKET, WhoisCache, socket_lookup
from taos.webactions.schema import RateLimiter

REQUEST_TIMEOUT_S = 10.0
# Tenggat total per koneksi (header + body + jawaban): pengumpulan data dibatasi DEFAULT_TIMEOUT_S
# per profil, jadi 30 detik longgar untuk permintaan sah dan memutus klien yang menetes (B54 M1).
REQUEST_DEADLINE_S = 30.0
# Satu tab SPA memakai ~6 koneksi biasa (browser HTTP/1.1) + 1 stream. 24 per alamat = 4 tab per
# perangkat; 48 total = dua perangkat sibuk penuh atau beberapa perangkat ringan. Thread murah,
# tetapi tiap permintaan membuka satu pembaca SQLite `mode=ro` (WAL: pembaca tidak saling kunci,
# memori kecil): 48 serentak masih ringan untuk Pi 5. Kelebihan dijawab 503 cepat, bukan ditutup.
MAX_CONNECTIONS = 48
MAX_PER_IP = 24
type AuthMode = Literal["token", "tailnet"]


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class DashboardApp:
    profiles: tuple[str, ...]
    auth: Authenticator
    collect: CollectOptions
    refresh_s: int = 15
    allowed_hosts: tuple[str, ...] = ()
    request_timeout_s: float = REQUEST_TIMEOUT_S
    max_connections: int = MAX_CONNECTIONS
    request_deadline_s: float = REQUEST_DEADLINE_S
    max_per_ip: int = MAX_PER_IP
    clock: Callable[[], datetime] = field(default=_utcnow)
    # U1 (B58): API v1, stream SSE, SPA, TLS opsional.
    daemon: DaemonReader = field(default_factory=DaemonReader)
    overviews: OverviewCache = field(default_factory=OverviewCache)
    stream: StreamSettings = field(default_factory=StreamSettings)
    webapp: WebApp = field(default_factory=WebApp.load)
    tls: TlsProvider | None = None
    # B58: `token` (bawaan, per-profil) atau `tailnet` (identitas = alamat peer Tailscale).
    auth_mode: AuthMode = "token"
    allowed_peers: tuple[str, ...] = ()
    trust_loopback: bool = False
    # U3 (B60): identitas whois + aturan operator + cek pemisahan hak untuk aksi tulis.
    identity: IdentityPolicy = field(default_factory=IdentityPolicy)
    actions: DaemonActions = field(default_factory=DaemonActions)
    limiter: RateLimiter = field(default_factory=RateLimiter)
    refusal_limiter: RateLimiter = field(default_factory=RateLimiter)

    @property
    def tailnet(self) -> bool:
        return self.auth_mode == "tailnet"

    @classmethod
    def create(  # noqa: PLR0913 - opsi runtime, semua keyword-only
        cls,
        profiles: Sequence[str],
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_failures: int = 10,
        refresh_s: int = 15,
        allowed_hosts: Sequence[str] = (),
        request_timeout_s: float = REQUEST_TIMEOUT_S,
        max_connections: int = MAX_CONNECTIONS,
        request_deadline_s: float = REQUEST_DEADLINE_S,
        max_per_ip: int = MAX_PER_IP,
        clock: Callable[[], datetime] = _utcnow,
        daemon: DaemonReader | None = None,
        stream: StreamSettings | None = None,
        webapp: WebApp | None = None,
        tls: TlsProvider | None = None,
        auth_mode: AuthMode = "token",
        allowed_peers: Sequence[str] = (),
        trust_loopback: bool = False,
        operators: Sequence[str] = (),
        operator_nodes: Sequence[str] = (),
        tailscale_socket: Path = DEFAULT_SOCKET,
        whois: WhoisCache | None = None,
        privsep: PrivsepCache | None = None,
        actions: DaemonActions | None = None,
        local_peer: LocalPeerCheck = is_local_peer,
    ) -> "DashboardApp":
        """Mode token: memuat `dashboard.token` tiap profil (tanpa token = start ditolak). Mode
        tailnet: berkas token tidak dibaca sama sekali."""
        tokens = load_tokens(profiles) if auth_mode == "token" else {}
        return cls(
            profiles=tuple(profiles),
            auth=Authenticator(tokens, max_failures=max_failures),
            collect=CollectOptions(timeout_s=timeout_s),
            refresh_s=refresh_s,
            allowed_hosts=tuple(h.lower().rstrip(".") for h in allowed_hosts),
            request_timeout_s=request_timeout_s,
            max_connections=max_connections,
            request_deadline_s=request_deadline_s,
            max_per_ip=max_per_ip,
            clock=clock,
            daemon=daemon or DaemonReader(),
            stream=stream or StreamSettings(),
            webapp=webapp or WebApp.load(),
            tls=tls,
            auth_mode=auth_mode,
            allowed_peers=tuple(allowed_peers),
            trust_loopback=trust_loopback,
            actions=actions or DaemonActions(),
            identity=IdentityPolicy(
                operators=tuple(operators),
                operator_nodes=tuple(operator_nodes),
                whois=whois
                or (
                    WhoisCache(socket_lookup(tailscale_socket)) if auth_mode == "tailnet" else None
                ),
                privsep=privsep or PrivsepCache(tuple(profiles)),
                local_peer=local_peer,
            ),
        )

    def actor(
        self, peer: str, port: int, *, local: str | None = None, write: bool = False
    ) -> Actor:
        return resolve_actor(self.identity, tailnet=self.tailnet, peer=peer, port=port,
                             local=local, write=write)  # fmt: skip

    def views(self, allowed: Sequence[str], now: datetime) -> list[ProfileView]:
        return [collect_profile(p, self.collect, now) for p in self.profiles if p in allowed]
