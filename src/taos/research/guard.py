"""Penjaga kueri riset (docs/06 Risiko 8): kueri tidak boleh membocorkan posisi, ukuran order, atau
rahasia ke penyedia pihak ketiga.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import cast
from urllib.parse import unquote

from taos.research.errors import ResearchError

# Token panjang mirip kunci API (sama dengan pola redaksi log).
_KEY_LIKE = re.compile(r"[A-Za-z0-9_\-]{32,}")
_SENSITIVE_WORDS = re.compile(
    r"\b(my|our)\s+(position|positions|order|orders|balance|stop|entry|portfolio)\b", re.I
)
_MIN_SENSITIVE = 4  # angka pendek ("10", "4h") terlalu umum untuk dianggap bocoran
# URL dari model adalah saluran eksfiltrasi (review #52): kueri panjang dan token acak ditolak.
MAX_URL_QUERY = 300
_URL_RUN = re.compile(r"[A-Za-z0-9]{32,}")

SensitiveSource = Callable[[], Iterable[str]]
_MAX_DEPTH = 4


def _nothing() -> Iterable[str]:
    return ()


class QueryGuard:
    def __init__(
        self, *, secrets: Iterable[str] = (), sensitive: SensitiveSource = _nothing
    ) -> None:
        self._secrets = tuple(s for s in secrets if s)
        self._sensitive = sensitive

    def check(self, args: Mapping[str, object], *, url_params: frozenset[str]) -> None:
        texts = list(_strings(args))
        if not texts:
            return
        private = tuple(s for s in self._sensitive() if len(s) >= _MIN_SENSITIVE)
        for name, raw in texts:
            value = unquote(raw) if name in url_params else raw
            if any(secret in value for secret in self._secrets):
                raise _leak(name, "a secret")
            if name in url_params:
                _check_url(name, value)
            elif _KEY_LIKE.search(value):
                raise _leak(name, "a key-like token")
            if any(item in value for item in private):
                raise _leak(name, "an open position or order size")
            if _SENSITIVE_WORDS.search(value):
                raise _leak(name, "details about our own trading")


def _strings(values: Mapping[str, object]) -> Iterator[tuple[str, str]]:
    """Semua teks, termasuk yang bersarang (langkah browser `steps[].url`, B65)."""
    for name, value in values.items():
        yield from _nested(name, value, 0)


def _nested(name: str, value: object, depth: int) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield name, value
    elif depth < _MAX_DEPTH and isinstance(value, Mapping):
        for key, inner in cast("Mapping[object, object]", value).items():
            yield from _nested(str(key), inner, depth + 1)
    elif depth < _MAX_DEPTH and isinstance(value, (list, tuple)):
        for inner in cast("list[object] | tuple[object, ...]", value):
            yield from _nested(name, inner, depth + 1)


def _check_url(name: str, value: str) -> None:
    value = unquote(value)  # percent-encoding tidak boleh menyembunyikan isi (review #52)
    query = value.split("?", 1)[1] if "?" in value else ""
    if len(query) > MAX_URL_QUERY:
        raise _leak(name, f"a query string longer than {MAX_URL_QUERY} characters")
    for run in _URL_RUN.findall(value):
        if any(c.isdigit() for c in run) and any(c.isalpha() for c in run):
            raise _leak(name, "a key-like token")


def _leak(name: str, what: str) -> ResearchError:
    return ResearchError(
        "invalid_input",
        f"{name} looks like it contains {what}; research queries go to third parties and must"
        " not reveal positions, order sizes, or secrets",
    )
