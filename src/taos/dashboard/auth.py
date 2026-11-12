"""Token akses, sesi cookie, dan pembatas percobaan gagal dashboard (B46).

Token per profil berasal dari `<profil>/dashboard.token` (bukan `.env`, review #138 M3). Satu
token hanya membuka profilnya sendiri; token ganda antar profil ditolak saat start. Cookie berisi
id sesi acak (bukan token), disimpan di memori proses, kedaluwarsa, dan bisa mengumpulkan
beberapa profil bila operator membuka tautan `?token=` tiap profil di browser yang sama.
"""

import hashlib
import hmac
import ipaddress
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from taos.config.profile import ProfileError, profile_paths
from taos.dashboard.token import TokenFileError, read_token

SESSION_COOKIE = "taos_dash"


class DashboardError(Exception):
    """Dashboard tidak boleh start: token tidak ada/lemah/ganda, profil hilang, bind tidak sah."""


def load_tokens(profiles: Sequence[str]) -> dict[str, str]:
    """Token per profil. Satu profil saja yang tanpa token membuat dashboard menolak start."""
    tokens: dict[str, str] = {}
    for name in profiles:
        try:
            tokens[name] = read_token(profile_paths(name))
        except (ProfileError, TokenFileError) as exc:
            raise DashboardError(f"profile {name!r}: {exc}") from None
    _refuse_duplicates(tokens)
    return tokens


def _refuse_duplicates(tokens: Mapping[str, str]) -> None:
    # Token sama di dua profil menghapus isolasi profil (mis. paper membuka live).
    seen: dict[str, str] = {}
    for name, token in tokens.items():
        if token in seen:
            raise DashboardError(
                f"profiles {seen[token]!r} and {name!r} use the same token; give each profile"
                " its own dashboard.token"
            )
        seen[token] = name


@dataclass(frozen=True)
class AuthResult:
    profiles: tuple[str, ...]


def _digest(value: str) -> bytes:
    # Disamakan panjangnya dulu: compare_digest pada digest tidak membocorkan panjang token.
    return hashlib.sha256(value.encode("utf-8")).digest()


def client_key(client: str) -> str:
    """IPv6 dikelompokkan per /64: satu klien biasanya memegang seluruh prefiks itu."""
    try:
        address = ipaddress.ip_address(client)
    except ValueError:
        return client
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


class Authenticator:
    def __init__(  # noqa: PLR0913 - batas-batas keamanan, semua keyword-only
        self,
        tokens: Mapping[str, str],
        *,
        clock: Callable[[], float] = time.monotonic,
        max_failures: int = 10,
        window_s: float = 300,
        session_ttl_s: float = 12 * 3600,
        max_sessions: int = 256,
        max_clients: int = 4096,
    ) -> None:
        self._tokens = tuple((name, _digest(token)) for name, token in sorted(tokens.items()))
        self._clock = clock
        self._max_failures = max_failures
        self._window_s = window_s
        self._session_ttl_s = session_ttl_s
        self._max_sessions = max_sessions
        self._max_clients = max_clients
        self._lock = threading.Lock()
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()
        self._sessions: OrderedDict[str, tuple[tuple[str, ...], float]] = OrderedDict()

    def check_token(self, presented: str, client: str) -> AuthResult:
        """Profil yang dibuka token ini; kosong = gagal (dan dicatat untuk pembatas)."""
        digest = _digest(presented)
        # Bandingkan dengan SEMUA token tanpa berhenti di yang cocok (waktu konstan per profil).
        matches = [hmac.compare_digest(digest, expected) for _name, expected in self._tokens]
        profiles = tuple(
            name for (name, _), ok in zip(self._tokens, matches, strict=True) if ok and presented
        )
        if not profiles:
            self.record_failure(client)
        return AuthResult(profiles)

    def new_session(self, profiles: tuple[str, ...]) -> str:
        session = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[session] = (profiles, self._clock() + self._session_ttl_s)
            while len(self._sessions) > self._max_sessions:
                self._sessions.popitem(last=False)
        return session

    def check_session(self, session: str) -> tuple[str, ...]:
        with self._lock:
            entry = self._sessions.get(session)
            if entry is None:
                return ()
            profiles, expires = entry
            if self._clock() >= expires:
                del self._sessions[session]
                return ()
            return profiles

    def drop_session(self, session: str) -> None:
        """Logout (U1): id sesi lama tidak berlaku lagi di server, bukan hanya cookie dihapus."""
        with self._lock:
            self._sessions.pop(session, None)

    def record_failure(self, client: str) -> None:
        key = client_key(client)
        with self._lock:
            attempts = self._failures.setdefault(key, deque())
            self._failures.move_to_end(key)
            attempts.append(self._clock())
            self._prune(key)
            while len(self._failures) > self._max_clients:
                self._failures.popitem(last=False)  # LRU: memori pembatas tetap terbatas

    def blocked(self, client: str) -> bool:
        key = client_key(client)
        with self._lock:
            self._prune(key)
            attempts = self._failures.get(key)
            return attempts is not None and len(attempts) >= self._max_failures

    def _prune(self, key: str) -> None:
        attempts = self._failures.get(key)
        if attempts is None:
            return
        horizon = self._clock() - self._window_s
        while attempts and attempts[0] <= horizon:
            attempts.popleft()
        if not attempts:
            del self._failures[key]
