"""Kesehatan backend dan cooldown laju (docs/06 R13), dipersist di `research_state.json`.

Yang disimpan hanya diagnostik (kode dan waktu) dengan sidik jari versi TAOS: tidak pernah kueri,
hasil, cookie, atau teks hulu. Berkas ditulis atomik dengan izin 600.
"""

import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import taos
from taos.config.share import file_mode
from taos.research.errors import ErrorCode

# TTL jeda backend setelah kegagalan sementara (R13.1); laju mengunci seluruh saluran (R13.2).
# `setup_required` sengaja tidak dijeda: memeriksa kunci/modul itu murah dan lokal, dan jeda akan
# menahan saluran yang baru saja dikonfigurasi operator.
PAUSE_S: dict[ErrorCode, int] = {"timeout": 60, "upstream_error": 120}
RATE_COOLDOWN_S = 3600
MAX_STATE_BYTES = 256 * 1024


@dataclass(frozen=True)
class Pause:
    until: float
    code: str


class HealthState:
    def __init__(self, path: Path | None, *, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._pauses: dict[str, Pause] = {}
        self._cooldowns: dict[str, Pause] = {}
        self._load()

    # --- baca ------------------------------------------------------------------------------

    def paused(self, channel: str, action: str, backend: str) -> Pause | None:
        return self._active(self._pauses, f"{channel}/{action}/{backend}")

    def cooldown(self, channel: str) -> Pause | None:
        return self._active(self._cooldowns, channel)

    def seconds_left(self, pause: Pause) -> int:
        return max(1, int(pause.until - self._clock()) + 1)

    def snapshot(self) -> dict[str, dict[str, Pause]]:
        with self._lock:
            now = self._clock()
            return {
                "pauses": {k: v for k, v in self._pauses.items() if v.until > now},
                "cooldowns": {k: v for k, v in self._cooldowns.items() if v.until > now},
            }

    def _active(self, table: dict[str, Pause], key: str) -> Pause | None:
        with self._lock:
            entry = table.get(key)
            return entry if entry is not None and entry.until > self._clock() else None

    # --- tulis -----------------------------------------------------------------------------

    def record_failure(
        self, channel: str, action: str, backend: str, code: ErrorCode, retry_after_s: int | None
    ) -> int | None:
        """Catat kegagalan; kembalikan detik jeda yang berlaku (None jika tidak ada jeda)."""
        now = self._clock()
        with self._lock:
            if code == "rate_limited":
                wait = retry_after_s if retry_after_s and retry_after_s > 0 else RATE_COOLDOWN_S
                self._cooldowns[channel] = Pause(now + wait, code)
            elif code in PAUSE_S:
                wait = PAUSE_S[code]
                self._pauses[f"{channel}/{action}/{backend}"] = Pause(now + wait, code)
            else:
                return None
            self._save()
        return wait

    def record_success(self, channel: str, action: str, backend: str) -> None:
        with self._lock:
            if self._pauses.pop(f"{channel}/{action}/{backend}", None) is not None:
                self._save()

    # --- persistensi -----------------------------------------------------------------------

    def _load(self) -> None:
        path = self._path
        if path is None or not path.is_file() or path.is_symlink():
            return
        try:
            if path.stat().st_size > MAX_STATE_BYTES:
                return
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # state rusak = mulai bersih; hanya diagnostik
        if not isinstance(data, dict):
            return
        stored = cast("dict[str, object]", data)
        if stored.get("fingerprint") != taos.__version__:
            return  # versi lain: bukti lama tidak berlaku (R13.3)
        self._pauses = _table(stored.get("pauses"))
        self._cooldowns = _table(stored.get("cooldowns"))

    def _save(self) -> None:
        path = self._path
        if path is None:
            return
        payload = {
            "fingerprint": taos.__version__,
            "pauses": {k: [v.until, v.code] for k, v in self._pauses.items()},
            "cooldowns": {k: [v.until, v.code] for k, v in self._cooldowns.items()},
        }
        temporary = path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        # Profil yang dibagi dengan dashboard (U3, B60): 0640, selain itu tetap 0600.
        os.fchmod(fd, file_mode(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(temporary, path)


def _table(raw: object) -> dict[str, Pause]:
    table: dict[str, Pause] = {}
    if not isinstance(raw, dict):
        return table
    for key, value in cast("dict[object, object]", raw).items():
        if not isinstance(key, str) or not isinstance(value, list):
            continue
        pair = cast("list[object]", value)
        if len(pair) == 2 and isinstance(pair[0], (int, float)) and isinstance(pair[1], str):
            table[key] = Pause(float(pair[0]), pair[1])
    return table
