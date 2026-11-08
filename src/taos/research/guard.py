"""Penjaga kueri riset (docs/06 Risiko 8): kueri tidak boleh membocorkan posisi, ukuran order, atau
rahasia ke penyedia pihak ketiga.
"""

import re
from collections.abc import Callable, Iterable, Mapping

from taos.research.errors import ResearchError

# Token panjang mirip kunci API (sama dengan pola redaksi log).
_KEY_LIKE = re.compile(r"[A-Za-z0-9_\-]{32,}")
_SENSITIVE_WORDS = re.compile(
    r"\b(my|our)\s+(position|positions|order|orders|balance|stop|entry|portfolio)\b", re.I
)
_MIN_SENSITIVE = 4  # angka pendek ("10", "4h") terlalu umum untuk dianggap bocoran

SensitiveSource = Callable[[], Iterable[str]]


def _nothing() -> Iterable[str]:
    return ()


class QueryGuard:
    def __init__(
        self, *, secrets: Iterable[str] = (), sensitive: SensitiveSource = _nothing
    ) -> None:
        self._secrets = tuple(s for s in secrets if s)
        self._sensitive = sensitive

    def check(self, args: Mapping[str, object], *, url_params: frozenset[str]) -> None:
        texts = [(name, v) for name, v in args.items() if isinstance(v, str)]
        if not texts:
            return
        private = tuple(s for s in self._sensitive() if len(s) >= _MIN_SENSITIVE)
        for name, value in texts:
            if any(secret in value for secret in self._secrets):
                raise _leak(name, "a secret")
            if name not in url_params and _KEY_LIKE.search(value):
                raise _leak(name, "a key-like token")
            if any(item in value for item in private):
                raise _leak(name, "an open position or order size")
            if _SENSITIVE_WORDS.search(value):
                raise _leak(name, "details about our own trading")


def _leak(name: str, what: str) -> ResearchError:
    return ResearchError(
        "invalid_input",
        f"{name} looks like it contains {what}; research queries go to third parties and must"
        " not reveal positions, order sizes, or secrets",
    )
