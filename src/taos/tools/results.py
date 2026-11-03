"""Amplop hasil tool: disensor, path home disamarkan, dan ukurannya dibatasi (FR-TOOL-04/05)."""

import json
from pathlib import Path

from taos.obs.logging import redact

MAX_ERROR_BYTES = 2048
_HOME = str(Path.home())


def sanitise(text: str) -> str:
    """Sensor rahasia terdaftar dan pola umum; ganti path home dengan `~`."""
    return redact(text).replace(_HOME, "~")


def _dumps(value: object) -> str:
    # default=str: Decimal, datetime, dan Path menjadi teks, bukan float atau exception.
    return json.dumps(value, ensure_ascii=False, default=str)


def _cut(text: str, max_bytes: int) -> str:
    return text.encode("utf-8")[: max(max_bytes, 0)].decode("utf-8", errors="ignore")


def success_result(data: object, *, untrusted: bool, max_bytes: int) -> str:
    envelope = sanitise(_dumps({"ok": True, "data": data, "untrusted": untrusted}))
    if len(envelope.encode("utf-8")) <= max_bytes:
        return envelope
    # Terlalu besar: data dikirim sebagai potongan teks JSON agar amplop tetap JSON valid.
    serialised = sanitise(_dumps(data))
    skeleton = {"ok": True, "data": "", "untrusted": untrusted, "truncated": True}
    budget = max_bytes - len(_dumps(skeleton).encode("utf-8"))
    for _ in range(4):  # escape JSON bisa menambah byte; perkecil sampai muat
        skeleton["data"] = _cut(serialised, budget)
        envelope = _dumps(skeleton)
        if len(envelope.encode("utf-8")) <= max_bytes:
            return envelope
        budget -= len(envelope.encode("utf-8")) - max_bytes + 16
    skeleton["data"] = ""
    return _dumps(skeleton)


def error_result(message: str) -> str:
    """Hasil-error tanpa traceback, tersensor, total ≤ 2 KB."""
    clean = sanitise(message)
    envelope = _dumps({"ok": False, "error": clean})
    if len(envelope.encode("utf-8")) <= MAX_ERROR_BYTES:
        return envelope
    budget = MAX_ERROR_BYTES - len(_dumps({"ok": False, "error": ""}).encode("utf-8")) - 32
    while True:
        envelope = _dumps({"ok": False, "error": _cut(clean, budget) + "…"})
        if len(envelope.encode("utf-8")) <= MAX_ERROR_BYTES:
            return envelope
        budget -= 64
