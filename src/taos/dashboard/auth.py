"""Token akses, sesi cookie, dan pembatas percobaan gagal dashboard (B46).

Token berasal dari `.env` tiap profil (`DASHBOARD_TOKEN`). Satu token hanya membuka profil yang
token-nya sama, sehingga token profil paper tidak memperlihatkan profil live. Cookie berisi id
sesi acak (bukan token), disimpan di memori proses dan kedaluwarsa.
"""

import hashlib
import hmac
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from taos.config.profile import ProfileError, profile_paths
from taos.config.secrets import SecretsError, load_secrets

SESSION_COOKIE = "taos_dash"
MIN_TOKEN_LENGTH = 20


TOKEN_NAME = "DASHBOARD_TOKEN"  # noqa: S105 - nama variabel .env, bukan nilai
_GENERATE_HINT = "python3 -c 'import secrets; print(secrets.token_urlsafe(32))'"


class DashboardError(Exception):
    """Dashboard tidak boleh start (token tidak ada/lemah, profil tidak ada, bind tidak sah)."""


def load_tokens(profiles: Sequence[str]) -> dict[str, str]:
    """Token per profil. Satu profil saja yang tanpa token membuat dashboard menolak start."""
    tokens: dict[str, str] = {}
    for name in profiles:
        try:
            paths = profile_paths(name)
            secrets_ = load_secrets(paths.env)
        except (ProfileError, SecretsError) as exc:
            raise DashboardError(f"profile {name!r}: {exc}") from None
        if not secrets_.has(TOKEN_NAME):
            raise DashboardError(
                f"profile {name!r}: {TOKEN_NAME} is not set in {paths.env}; the dashboard never"
                f" runs without a token. Generate one with: {_GENERATE_HINT}"
            )
        token = secrets_.get(TOKEN_NAME)
        if len(token.strip()) < MIN_TOKEN_LENGTH:
            raise DashboardError(
                f"profile {name!r}: {TOKEN_NAME} must be at least {MIN_TOKEN_LENGTH} characters;"
                f" generate one with: {_GENERATE_HINT}"
            )
        tokens[name] = token.strip()
    return tokens


@dataclass(frozen=True)
class AuthResult:
    profiles: tuple[str, ...]


def _digest(value: str) -> bytes:
    # Disamakan panjangnya dulu: compare_digest pada digest tidak membocorkan panjang token.
    return hashlib.sha256(value.encode("utf-8")).digest()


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
    ) -> None:
        self._tokens = tuple((name, _digest(token)) for name, token in sorted(tokens.items()))
        self._clock = clock
        self._max_failures = max_failures
        self._window_s = window_s
        self._session_ttl_s = session_ttl_s
        self._max_sessions = max_sessions
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}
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

    def record_failure(self, client: str) -> None:
        with self._lock:
            attempts = self._failures.setdefault(client, deque())
            attempts.append(self._clock())
            self._prune(client)

    def blocked(self, client: str) -> bool:
        with self._lock:
            self._prune(client)
            attempts = self._failures.get(client)
            return attempts is not None and len(attempts) >= self._max_failures

    def _prune(self, client: str) -> None:
        attempts = self._failures.get(client)
        if attempts is None:
            return
        horizon = self._clock() - self._window_s
        while attempts and attempts[0] <= horizon:
            attempts.popleft()
        if not attempts:
            del self._failures[client]
