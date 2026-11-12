"""Body aksi U4a (B61): setelan, rahasia, restart. Murni; dipakai dashboard DAN daemon.

Nilai rahasia dibungkus `SecretValue`: `str()`/`repr()` hanya HMAC berkunci acak per proses,
sehingga sidik idempotensi, log, dan audit tidak pernah memuat nilai (atau hash polosnya).
"""

import hashlib
import hmac
import re
import secrets
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from typing import cast

from taos.config.secrets import KNOWN_SECRETS
from taos.settings.fields import MAX_SYMBOLS, SYMBOL, spec_for
from taos.settings.secretfmt import SecretFormatError, check_value
from taos.webactions.verror import ValidationError

type Body = Mapping[str, object]
type Params = dict[str, object]
MAX_CHANGES = 32
_HASH = re.compile(r"[0-9a-f]{64}")
_STAGED = re.compile(r"st-[0-9a-f]{16}")
_DECIMAL = re.compile(r"-?[0-9]{1,12}(\.[0-9]{1,12})?")
_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
_PROCESS_KEY = secrets.token_bytes(32)


class SecretValue:
    """Nilai rahasia yang tidak bisa tercetak. `reveal()` hanya dipanggil penulis `.env`."""

    __slots__ = ("_digest", "_value")

    def __init__(self, value: str) -> None:
        self._value = value
        self._digest = hmac.new(_PROCESS_KEY, value.encode(), hashlib.sha256).hexdigest()[:32]

    def reveal(self) -> str:
        return self._value

    def __str__(self) -> str:
        return f"secret:{self._digest}"

    __repr__ = __str__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SecretValue) and hmac.compare_digest(self._digest, other._digest)

    def __hash__(self) -> int:
        return hash(self._digest)


def _bad(message: str) -> ValidationError:
    return ValidationError("bad_request", message)


def _value(path: str, value: object) -> object:
    spec = spec_for(path)
    if spec is None:
        raise _bad(f"{path[:80]} is not editable from the web")
    kind = spec.kind
    if kind == "decimal":
        if not isinstance(value, str) or not _DECIMAL.fullmatch(value):
            raise _bad(f'{path}: decimal values are strings like "1.5"')
        try:
            Decimal(value)
        except InvalidOperation:
            raise _bad(f"{path}: not a decimal") from None
        return value
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int) or not -(10**9) < value < 10**9:
            raise _bad(f"{path}: must be an integer")
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            raise _bad(f"{path}: must be true or false")
        return value
    if kind == "enum":
        if value not in (spec.choices or ()):
            raise _bad(f"{path}: must be one of {', '.join(spec.choices or ())}")
        return value
    if kind == "time":
        if not isinstance(value, str) or not _TIME.fullmatch(value):
            raise _bad(f"{path}: must be HH:MM")
        return value
    return _symbols(path, value)


def _symbols(path: str, value: object) -> list[str]:
    if not isinstance(value, list) or len(cast("list[object]", value)) > MAX_SYMBOLS:
        raise _bad(f"{path}: must be a list of at most {MAX_SYMBOLS} symbols")
    items = cast("list[object]", value)
    if not all(isinstance(v, str) and SYMBOL.fullmatch(v) for v in items):
        raise _bad(f"{path}: symbols look like BTC/USDT or BTC/USDC:USDC")
    if len(set(cast("list[str]", items))) != len(items):
        raise _bad(f"{path}: duplicate symbols")
    return [str(v) for v in items]


def _apply(body: Body, _profile: str) -> Params:
    base = body.get("base_hash")
    if not isinstance(base, str) or not _HASH.fullmatch(base):
        raise _bad("base_hash must be the file_hash from GET settings")
    raw = body.get("changes")
    if not isinstance(raw, list) or not 1 <= len(cast("list[object]", raw)) <= MAX_CHANGES:
        raise _bad(f"changes must be a list of 1..{MAX_CHANGES} items")
    changes: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in cast("list[object]", raw):
        if not isinstance(item, dict) or set(cast("dict[str, object]", item)) != {"path", "value"}:
            raise _bad("each change is {path, value}")
        entry = cast("dict[str, object]", item)
        path = entry["path"]
        if not isinstance(path, str) or len(path) > 100 or path in seen:
            raise _bad("change paths must be unique strings")
        seen.add(path)
        changes.append({"path": path, "value": _value(path, entry["value"])})
    return {"base_hash": base, "changes": changes}


def _cancel(body: Body, _profile: str) -> Params:
    value = body.get("staged_id")
    if not isinstance(value, str) or not _STAGED.fullmatch(value):
        raise _bad("staged_id is missing or not valid")
    return {"staged_id": value}


def _name(body: Body) -> str:
    name = body.get("name")
    if not isinstance(name, str) or name not in KNOWN_SECRETS:
        raise _bad("name must be one of the known secrets")
    return name


def _secret_set(body: Body, _profile: str) -> Params:
    name = _name(body)
    try:
        value = check_value(name, body.get("value"))
    except SecretFormatError as exc:
        raise ValidationError("bad_secret_format", str(exc)) from None
    return {"name": name, "value": SecretValue(value)}


def _secret_unset(body: Body, _profile: str) -> Params:
    return {"name": _name(body)}


def _nothing(_body: Body, _profile: str) -> Params:
    return {}


type Row = tuple[str, str, str, Callable[[Body, str], Params], dict[str, bool]]
U4_SPECS: tuple[Row, ...] = (
    ("settings-apply", "settings", "base_hash changes", _apply, {"confirm": True}),
    ("settings-cancel", "settings", "staged_id", _cancel, {}),
    ("secret-set", "secrets", "name value", _secret_set, {"confirm": True}),
    ("secret-unset", "secrets", "name", _secret_unset, {"confirm": True}),
    ("daemon-restart", "restart", "", _nothing, {"confirm": True}),
)
U4_RATE_LIMITS: Mapping[str, tuple[int, int]] = {
    "settings": (10, 600), "secrets": (5, 3600), "restart": (3, 3600),
}  # fmt: skip
