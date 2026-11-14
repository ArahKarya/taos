"""Kontrak aksi web U3 (B60): nama, kelas batas laju, konfirmasi, dan validasi body.

Modul murni (tanpa I/O): dipakai dashboard SEBELUM meneruskan ke daemon dan dipakai ULANG oleh
daemon (dashboard yang disusupi tidak bisa melewati validasi). Kunci body yang tidak dikenal
ditolak.
"""

import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import cast

from taos.webactions.settings_schema import U4_RATE_LIMITS, U4_SPECS
from taos.webactions.verror import ValidationError

IDEM_KEY = re.compile(r"[A-Za-z0-9_-]{16,64}")
_VENUE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_STRATEGY = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_PIPELINE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
# Review L4: `\d` di pola str menerima angka Unicode (mis. Arab-Indik); hanya ASCII di sini.
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_BPS = re.compile(r"[0-9]{1,3}(\.[0-9]{1,4})?")
_SPAN = re.compile(r"[0-9]{1,4}[hdw]")
_GRID = re.compile(r"[a-z0-9_.]{1,64}=[0-9.,-]{1,100}")
_JOB = re.compile(r"bt-[0-9a-f]{8,32}")
_CHECK = re.compile(r"[0-9a-f]{6}")
_SHA = re.compile(r"[0-9a-f]{64}")
_TEMPLATE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
MAX_SOURCE_BYTES = 20_000  # = skills.source_check.MAX_SOURCE_BYTES (modul ini tanpa impor berat)
# U5 (B63): promosi/demosi mode.
_MODE = re.compile(r"paper|shadow|live_micro|live")
_PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_STAGE = re.compile(r"ps-[0-9a-f]{16}")
MAX_REASON = 500
MAX_CHAT = 4000
MAX_GRID = 4

type Body = Mapping[str, object]
type Params = dict[str, object]


def _bad(message: str) -> ValidationError:
    return ValidationError("bad_request", message)


def _text(body: Body, key: str, pattern: re.Pattern[str], *, required: bool = True) -> str | None:
    value = body.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise _bad(f"{key} is missing or not valid")
    return value


def _venue(body: Body, _profile: str) -> Params:
    return {"venue": _text(body, "venue", _VENUE, required=False)}


def _strategy(body: Body, _profile: str) -> Params:
    return {"strategy": _text(body, "strategy", _STRATEGY)}


def _pipeline(body: Body, _profile: str) -> Params:
    return {"pipeline": _text(body, "pipeline", _PIPELINE)}


def _backtest(body: Body, _profile: str) -> Params:
    mode = body.get("mode")
    if mode == "sweep":
        raise ValidationError("mode_not_allowed", "sweep (in-sample) is CLI-only")
    if mode not in {"run", "walkforward"}:
        raise _bad("mode must be run or walkforward")
    params: Params = {"strategy": _text(body, "strategy", _STRATEGY), "mode": mode}
    params |= {k: _text(body, k, _DAY) for k in ("from", "to")}
    params |= {k: _text(body, k, _BPS, required=False) for k in ("fee_bps", "slippage_bps")}
    if mode == "walkforward":
        params |= {k: _text(body, k, _SPAN) for k in ("train", "test")}
        params |= {k: _text(body, k, _SPAN, required=False) for k in ("step", "holdout")}
        params["grid"] = _grid(body.get("grid"))
    elif any(k in body for k in ("train", "test", "step", "holdout", "grid")):
        raise _bad("train/test/step/holdout/grid are walk-forward options")
    _check_span(str(params["from"]), str(params["to"]))
    if "version_id" in body:  # U4b: backtest versi tersimpan tertentu
        params["version_id"] = _version_id(body)
    return params


# Review M4: job web dibatasi agar riwayat yang diambil dari API publik tetap kecil.
MAX_SPAN_DAYS = 365
MAX_AGE_DAYS = 3 * 365 + 1


def _today() -> date:
    return datetime.now(UTC).date()


def _check_span(start: str, end: str) -> None:
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise _bad("from/to must be real dates") from None
    if first >= last:
        raise _bad("from must be before to")
    if (last - first).days > MAX_SPAN_DAYS:
        raise ValidationError("span_too_large", f"at most {MAX_SPAN_DAYS} days per web backtest")
    today = _today()
    if first < today - timedelta(days=MAX_AGE_DAYS):
        raise ValidationError("span_too_large", "from must be within the last 3 years")
    if last > today + timedelta(days=1):
        raise _bad("to must not be in the future")


def _grid(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(cast("list[object]", value)) > MAX_GRID:
        raise _bad(f"grid must be a list of at most {MAX_GRID} entries")
    items = cast("list[object]", value)
    if not all(isinstance(v, str) and _GRID.fullmatch(v) for v in items):
        raise _bad("grid entries must look like path=v1,v2")
    return [str(v) for v in items]


def _job(body: Body, _profile: str) -> Params:
    return {"job_id": _text(body, "job_id", _JOB)}


def _proposal(body: Body, _profile: str, *, check: bool) -> Params:
    value = body.get("proposal_id")
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 2**31:
        raise _bad("proposal_id must be a positive integer")
    params: Params = {"proposal_id": value}
    if check:
        params["check"] = _text(body, "check", _CHECK)
    return params


def _chat(body: Body, _profile: str) -> Params:
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_CHAT:
        raise _bad(f"text must be 1..{MAX_CHAT} characters")
    if any(ord(c) < 32 and c not in "\n\t" for c in text):
        raise _bad("text contains control characters")
    return {"text": text}


def _nothing(_body: Body, _profile: str) -> Params:
    return {}


# --- U4b (B62): editor strategi ---------------------------------------------------------------


def _version_id(body: Body) -> int:
    value = body.get("version_id")
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 2**53:
        raise _bad("version_id must be a positive integer")
    return value


def _content(body: Body) -> str:
    value = body.get("content")
    if not isinstance(value, str) or not value.strip():
        raise _bad("content must be the SKILL.md text")
    if len(value.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValidationError("too_large", f"SKILL.md is larger than {MAX_SOURCE_BYTES} bytes")
    if any((ord(c) < 32 and c not in "\n\t") or c == "\x7f" for c in value):
        raise _bad("content contains control characters")
    return value


def _save(body: Body, _profile: str) -> Params:
    return {"strategy": _text(body, "strategy", _STRATEGY), "content": _content(body),
            "base_sha256": _text(body, "base_sha256", _SHA)}  # fmt: skip


def _create(body: Body, _profile: str) -> Params:
    return {"strategy": _text(body, "strategy", _STRATEGY),
            "template": _text(body, "template", _TEMPLATE)}  # fmt: skip


def _activate(body: Body, _profile: str) -> Params:
    params: Params = {"strategy": _text(body, "strategy", _STRATEGY),
                      "sha256": _text(body, "sha256", _SHA), "version_id": None}  # fmt: skip
    if body.get("version_id") is not None:
        params["version_id"] = _version_id(body)
    return params


def _restore(body: Body, _profile: str) -> Params:
    target = body.get("to")
    if target not in {"watch", "draft"}:
        raise _bad("to must be watch or draft (never straight to active)")
    return {"strategy": _text(body, "strategy", _STRATEGY), "to": target}


# --- U5 (B63): promosi/demosi mode -------------------------------------------------------------


def _confirm_mode(body: Body, expected: object) -> None:
    """Promosi: mode target diketik ulang (selain nama profil) - U5, B63."""
    if body.get("confirm_mode") != expected:
        raise ValidationError("confirm_mismatch", "type the target mode to confirm")


def _promote(body: Body, _profile: str) -> Params:
    target = _text(body, "target", _MODE)
    _confirm_mode(body, target)
    return {"target": target,
            "paper_profile": _text(body, "paper_profile", _PROFILE, required=False),
            "script_profile": _text(body, "script_profile", _PROFILE, required=False)}  # fmt: skip


def _commit(body: Body, _profile: str) -> Params:
    # Target ada di stage; daemon membandingkan `confirm_mode` dengan stage itu.
    return {"stage_id": _text(body, "stage_id", _STAGE),
            "confirm_mode": _text(body, "confirm_mode", _MODE)}  # fmt: skip


def _stage(body: Body, _profile: str) -> Params:
    return {"stage_id": _text(body, "stage_id", _STAGE)}


def _demote(body: Body, _profile: str) -> Params:
    return {"target": _text(body, "target", _MODE)}


@dataclass(frozen=True)
class ActionSpec:
    name: str
    klass: str
    keys: frozenset[str]
    parse: Callable[[Body, str], Params]
    confirm: bool = False
    reason: bool = False


def _spec(name: str, klass: str, keys: str, parse: Callable[[Body, str], Params],
          **flags: bool) -> ActionSpec:  # fmt: skip
    extra = {"confirm"} if flags.get("confirm") else set[str]()
    extra |= {"reason"} if flags.get("reason") else set[str]()
    allowed = frozenset({"idempotency_key", *keys.split(), *extra})
    return ActionSpec(name, klass, allowed, parse, **flags)


_BT_KEYS = "strategy mode from to fee_bps slippage_bps train test step holdout grid version_id"
SPECS: Mapping[str, ActionSpec] = {
    s.name: s
    for s in (
        _spec("kill", "emergency", "venue", _venue, confirm=True),
        _spec("panic", "emergency", "venue", _venue, confirm=True),
        _spec("resume", "emergency", "venue", _venue, confirm=True, reason=True),
        _spec("strategy-pause", "control", "strategy", _strategy),
        _spec("strategy-unpause", "control", "strategy", _strategy, confirm=True),
        _spec("pipeline-run", "control", "pipeline", _pipeline),
        _spec("backtest", "backtest", _BT_KEYS, _backtest),
        _spec("backtest-cancel", "control", "job_id", _job),
        _spec("memory-accept", "control", "proposal_id check",
              lambda b, p: _proposal(b, p, check=True)),
        _spec("memory-reject", "control", "proposal_id",
              lambda b, p: _proposal(b, p, check=False)),
        _spec("chat", "chat", "text", _chat),
        _spec("chat-new", "control", "", _nothing),
        # U4a (B61): setelan + kunci, dieksekusi daemon (taos.webactions.settings).
        *(_spec(name, klass, keys, parse, **flags) for name, klass, keys, parse, flags in U4_SPECS),
        # U4b (B62): editor strategi; eksekusi di daemon, dashboard tidak pernah menulis berkas.
        _spec("strategy-save", "control", "strategy content base_sha256", _save),
        _spec("strategy-create", "control", "strategy template", _create),
        _spec("strategy-activate", "control", "strategy sha256 version_id", _activate,
              confirm=True),
        _spec("strategy-archive", "control", "strategy", _strategy, confirm=True),
        _spec("strategy-restore", "control", "strategy to", _restore, confirm=True),
        # U5 (B63). Tidak ada kunci override: kunci tak dikenal ditolak di `validate`.
        _spec("promote", "promotion", "target confirm_mode paper_profile script_profile",
              _promote, confirm=True),
        _spec("promote-commit", "promotion", "stage_id confirm_mode", _commit, confirm=True),
        _spec("promote-cancel", "control", "stage_id", _stage),
        _spec("demote", "emergency", "target", _demote, confirm=True),
        # A1 (B66): mematikan autopilot seketika (menyalakan = setelan U4a, bukan aksi ini).
        _spec("autopilot-off", "control", "", _nothing, confirm=True),
        # A1 §5.3: siklus sekarang (hanya `next_run_at` job autopilot; pagar siklus tetap).
        _spec("autopilot-run-now", "control", "", _nothing, confirm=True),
    )
}  # fmt: skip
RATE_LIMITS: Mapping[str, tuple[int, int]] = {
    "emergency": (6, 60), "control": (20, 60), "chat": (10, 60), "backtest": (6, 3600),
    **U4_RATE_LIMITS,
    "validate": (60, 60),  # U4b: `POST strategies/validate` per peer (bukan aksi)
    "promotion": (6, 3600),
    "promotion_read": (30, 60),  # review L2: `GET promotion` per peer (evaluasi di daemon)
    "regime_read": (12, 60),  # `GET regime`: tiap kunci cache baru = ambil candle dari bursa
    "significance_read": (30, 60),  # review M4: `GET strategies/{n}/significance` (Monte Carlo)
}  # fmt: skip
# Body maksimum per aksi (dashboard); aksi yang membawa SKILL.md lebih besar dari 8 KiB.
MAX_BODY = 8192
MAX_BODY_FOR: Mapping[str, int] = {"strategy-save": 64 * 1024}


@dataclass(frozen=True)
class Validated:
    spec: ActionSpec
    idempotency_key: str
    params: Params
    reason: str | None


def validate(name: str, body: Body, profile: str) -> Validated:
    spec = SPECS.get(name)
    if spec is None:
        raise ValidationError("not_found", "unknown action")
    unknown = sorted(set(body) - spec.keys)
    if unknown:
        raise _bad(f"unknown keys: {', '.join(unknown)[:200]}")
    key = body.get("idempotency_key")
    if not isinstance(key, str) or not IDEM_KEY.fullmatch(key):
        raise _bad("idempotency_key must match [A-Za-z0-9_-]{16,64}")
    if spec.confirm and body.get("confirm") != profile:
        raise ValidationError("confirm_mismatch", "type the profile name to confirm")
    reason = _reason(body) if spec.reason else None
    return Validated(spec, key, spec.parse(body, profile), reason)


def _reason(body: Body) -> str:
    value = body.get("reason")
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_REASON:
        raise ValidationError("reason_required", f"a reason (1..{MAX_REASON} chars) is required")
    if any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValidationError("reason_required", "reason contains control characters")
    return value.strip()


@dataclass
class RateLimiter:
    """Jendela geser per (kunci, kelas). `factor` > 1 untuk lapis kedua di daemon."""

    clock: Callable[[], float] = time.monotonic
    factor: int = 1
    _hits: dict[tuple[str, str], deque[float]] = field(
        default_factory=dict[tuple[str, str], deque[float]]
    )
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def allow(self, key: str, klass: str) -> int | None:
        """None = boleh (dan dicatat); selain itu detik sampai boleh lagi."""
        limit, window = RATE_LIMITS[klass]
        now = self.clock()
        with self._lock:
            hits = self._hits.setdefault((key, klass), deque())
            while hits and now - hits[0] >= window:
                hits.popleft()
            if len(hits) >= limit * self.factor:
                return max(1, int(window - (now - hits[0])) + 1)
            hits.append(now)
            if len(self._hits) > 1024:  # batas memori: kunci yang sudah sepi dibuang
                for stale in [k for k, v in self._hits.items() if not v]:
                    del self._hits[stale]
            return None
