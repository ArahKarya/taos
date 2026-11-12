"""Envelope JSON API v1 dashboard (U1, B58): `{ok, data, meta}` / `{ok: false, error}`.

Uang, qty, harga, dan persentase selalu string desimal polos (`dec`). Encoder menolak `float` di
mana pun (aturan #3): angka keuangan yang lolos sebagai float adalah bug, bukan format.
"""

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

from taos.obs.redaction import redact_log

API_VERSION = "1"
JSON_TYPE = "application/json; charset=utf-8"


class ApiError(Exception):
    """Jawaban error terkontrol: status HTTP, kode mesin, pesan aman (tanpa rahasia/path)."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        headers: tuple[tuple[str, str], ...] = (),
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers


def dec(value: Decimal | None) -> str | None:
    """Desimal polos tanpa eksponen; -0 menjadi 0. None tetap None (= tidak diketahui)."""
    if value is None:
        return None
    if value == 0:
        return "0"
    text = format(value.normalize(), "f")
    return text


# Path absolut berdiri sendiri; bagian path URL (`https://host/a/b`) tidak disentuh agar URL
# tetap terbaca (kredensial di URL tetap disensor `redact`).
_ABSOLUTE_PATH = re.compile(r"(?<![\w:/.~-])(?:/[^/\s'\"]+)+/([^/\s'\"]+)")
MAX_TEXT = 4000
REDACTED_TEXT = "***"
# Karakter yang bisa menjadi bagian token/kunci (ekor/kepala potongan dibuang).
_TOKEN_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-+/=.~:%")


def _token_run_end(text: str) -> int:
    """Panjang deretan karakter token di awal `text` (loop: linear, tanpa backtracking regex)."""
    for index, char in enumerate(text):
        if char not in _TOKEN_CHARS:
            return index
    return len(text)


def clip_raw(text: str, limit: int) -> str:
    """Potong teks mentah SEBELUM redaksi tanpa menyisakan potongan rahasia: potongan kunci yang
    terlalu pendek untuk dikenali pola tidak boleh lolos. Untuk teks yang dipotong, ekor token di
    titik potong DAN deretan token di kepala (bisa jadi potongan dari teks sebelumnya) dibuang."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    head = _token_run_end(cut)
    tail = len(cut) - _token_run_end(cut[::-1])
    if head >= tail:
        return REDACTED_TEXT  # seluruh potongan satu deretan token
    return REDACTED_TEXT + cut[head:tail] if head else cut[:tail]


def redact_text(text: str) -> str:
    """Redaksi lengkap teks bebas: path absolut diringkas, lalu redaksi ketat yang sama dengan
    filter penulis log (`obs.redaction.redact_log`)."""
    return redact_log(_ABSOLUTE_PATH.sub(r"\1", text))


def safe_text(value: object) -> str | None:
    """Teks bebas dari journal/state (detail, error, alasan, rationale, usulan): rahasia disensor
    dan path absolut diringkas ke nama berkasnya sebelum dikirim ke browser (B58)."""
    if value is None:
        return None
    return redact_text(clip_raw(str(value), MAX_TEXT))


def safe_clip(value: str, *, raw_limit: int, limit: int) -> tuple[str, bool]:
    """`safe_text` dengan batas keluaran sendiri; True = teks dipotong."""
    clipped = clip_raw(value, raw_limit)
    out = redact_text(clipped)
    # Memotong SESUDAH redaksi aman: teks yang tersisa sudah tanpa rahasia.
    return out[:limit], clipped != value or len(out) > limit


def iso(value: datetime | str | None) -> str | None:
    """Waktu ISO-8601 UTC berakhiran `Z`; teks yang tidak bisa diparse menjadi None."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def age_s(value: datetime | str | None, now: datetime) -> int | None:
    if value is None:
        return None
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(int((now - moment).total_seconds()), 0)


def meta(now: datetime, extra: Mapping[str, object] | None = None) -> dict[str, object]:
    return {"api_version": API_VERSION, "server_time": iso(now), **(extra or {})}


def ok_body(
    data: object, *, now: datetime, extra: Mapping[str, object] | None = None
) -> dict[str, object]:
    return {"ok": True, "data": data, "meta": meta(now, extra)}


def error_body(error: ApiError) -> dict[str, object]:
    return {"ok": False, "error": {"code": error.code, "message": error.message}}


def _check(value: object) -> None:
    # json.dumps menerima float diam-diam; telusuri dulu agar float tidak pernah terkirim.
    if isinstance(value, float):
        raise TypeError("float values are not allowed in API JSON; use dec()")
    if isinstance(value, Mapping):
        for item in cast("Mapping[object, object]", value).values():
            _check(item)
    elif isinstance(value, list | tuple):
        for item in cast("Sequence[object]", value):
            _check(item)


def _refuse(value: object) -> object:
    raise TypeError(f"cannot encode {type(value).__name__} in API JSON")


def dumps(body: object) -> bytes:
    _check(body)
    return json.dumps(body, default=_refuse, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
