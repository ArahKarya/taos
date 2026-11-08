"""Taksonomi error riset (docs/06 R6-R7): kode terpadu, petunjuk tindakan, dan klasifikasi.

Prinsip: jangan menyimpulkan kategori lebih kuat dari bukti. Kegagalan jaringan bukan bukti perlu
login; kegagalan penyedia pencarian bukan pembatasan laju di situs tujuan.
"""

from typing import Final, Literal

import httpx

ErrorCode = Literal[
    "setup_required",
    "login_required",
    "upstream_error",
    "timeout",
    "rate_limited",
    "blocked",
    "busy",
    "not_found",
    "invalid_input",
]

# Kode final: mencoba backend lain tidak ada gunanya (R7).
FINAL: Final[frozenset[ErrorCode]] = frozenset(
    {"not_found", "invalid_input", "blocked", "rate_limited", "login_required", "busy"}
)

HINTS: Final[dict[ErrorCode, str]] = {
    "setup_required": "This channel needs a key or tool; ask the operator. Do not retry.",
    "login_required": "Content needs a login. Keep what you have; never log in for the user.",
    "upstream_error": "The source is failing right now. Report it; do not retry in a loop.",
    "timeout": "The source did not answer in time. Do not retry in a loop.",
    "rate_limited": "The source is rate limiting. Wait the stated seconds; do not switch backend.",
    "blocked": "The platform asked for human verification. Stop using this source for now.",
    "busy": "The research budget for this cycle is used up. Decide with what you have.",
    "not_found": "Nothing exists at that target. Check the id or link.",
    "invalid_input": "Arguments are wrong. Call research_catalog for the exact parameters.",
}


class ResearchError(Exception):
    """Kegagalan yang sudah dipetakan ke kode terpadu."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        hint: str | None = None,
        retry_after_s: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message
        self.hint = hint
        self.retry_after_s = retry_after_s


def classify(exc: BaseException) -> ResearchError:  # noqa: PLR0911 - satu cabang per kategori
    """Klasifikasi generik untuk pengecualian yang tidak dipetakan backend (R6)."""
    if isinstance(exc, ResearchError):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 404:
            return ResearchError("not_found", "HTTP 404")
        if status == 429:
            return ResearchError("rate_limited", "HTTP 429")
        return ResearchError("upstream_error", f"HTTP {status}")
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return ResearchError("timeout", type(exc).__name__)
    if isinstance(exc, httpx.TransportError):
        return ResearchError("upstream_error", f"network error: {type(exc).__name__}")
    if isinstance(exc, (FileNotFoundError, ModuleNotFoundError)):
        return ResearchError("setup_required", f"missing tool: {type(exc).__name__}")
    return ResearchError("upstream_error", type(exc).__name__)
