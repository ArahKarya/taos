"""Satu permintaan JSON per baris -> satu jawaban JSON per baris.

Permintaan: `{"method": str, "params": {...}}`. Jawaban: `{"ok": true, "result": ...}` atau
`{"ok": false, "error": str}`. Decimal dan datetime dikirim sebagai string (tanpa float).
"""

import json
from datetime import datetime
from decimal import Decimal
from typing import Any, cast

MAX_LINE = 1024 * 1024
ENCODING = "utf-8"


class ProtocolError(ValueError):
    """Permintaan tidak valid; dikirim balik sebagai error, server tetap hidup."""


def _default(value: object) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"cannot encode {type(value).__name__}")


def encode(message: object) -> bytes:
    return (json.dumps(message, default=_default, separators=(",", ":")) + "\n").encode(ENCODING)


def decode_request(line: bytes) -> tuple[str, dict[str, object]]:
    try:
        message = json.loads(line.decode(ENCODING))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProtocolError("request is not valid JSON") from None
    if not isinstance(message, dict):
        raise ProtocolError("request must be a JSON object")
    body = cast("dict[str, Any]", message)
    method, params = body.get("method"), body.get("params", {})
    if not isinstance(method, str):
        raise ProtocolError("method must be a string")
    if not isinstance(params, dict):
        raise ProtocolError("params must be an object")
    return method, {str(k): v for k, v in cast("dict[object, object]", params).items()}
