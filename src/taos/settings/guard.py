"""Guard start (U4a, B61): perubahan config/`.env` dari web tidak pernah membuat daemon mati total.

Setiap penulisan web meninggalkan penanda `pending.json` (backup + hash baru). Di setiap start
(`taos config-recover` sebagai ExecStartPre pertama, dan `taos run` sendiri) penanda diperiksa:

- berkas gagal dimuat (skema, kombinasi, mode, `.env`, kunci wajib) -> backup dipulihkan;
- start sebelumnya dengan berkas ini tidak pernah dikonfirmasi (crash / doctor gagal) -> dipulihkan;
- berkas sudah diubah CLI sejak itu (hash beda) -> penanda dibuang, tidak ada yang dipulihkan.

`taos run` menghapus penanda (konfirmasi) setelah runtime, penjadwal, dan socket berjalan.
"""

import contextlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from taos.config.loader import ConfigError, parse_config
from taos.config.profile import ProfilePaths
from taos.settings.files import (
    SettingsWriteError,
    atomic_replace,
    backup_dir,
    file_hash,
    read_bytes,
    restore,
)

_log = logging.getLogger("taos.settings")
MARKER = "pending.json"
RUNNABLE_MODES = frozenset({"paper", "shadow", "live_micro"})  # = taos.run.RUN_MODES (diuji)
TRACKED = ("config.yaml", ".env")
DOCTOR_CODES = {"config": "config_invalid", "secrets": "secrets_invalid",
                "env_permissions": "secrets_invalid"}  # fmt: skip


@dataclass(frozen=True)
class Recovery:
    reason: str
    restored: tuple[str, ...]
    failed_hash: str | None


def invocation() -> str:
    """Satu start layanan: ExecStartPre dan ExecStart berbagi INVOCATION_ID systemd."""
    return os.environ.get("INVOCATION_ID") or f"pid-{os.getpid()}"


def _marker_path(paths: ProfilePaths) -> Path:
    return backup_dir(paths.root) / MARKER


def _read_marker(paths: ProfilePaths) -> dict[str, Any] | None:
    path = paths.root / ".settings-backup" / MARKER
    if not path.exists():
        return None
    try:
        data: object = json.loads(read_bytes(path))
    except (SettingsWriteError, ValueError):
        _log.warning("settings pending marker unreadable; ignoring it")
        return None
    return cast("dict[str, Any]", data) if isinstance(data, dict) else None


def _write_marker(paths: ProfilePaths, data: dict[str, Any]) -> None:
    atomic_replace(_marker_path(paths), json.dumps(data).encode(), mode=0o600)


def mark(paths: ProfilePaths, name: str, backup_name: str | None, new_hash: str) -> None:
    """Catat penulisan web. Backup pertama sejak konfirmasi terakhir dipertahankan: itulah berkas
    yang terakhir terbukti bisa start."""
    data = _read_marker(paths) or {"files": {}}
    files = cast("dict[str, dict[str, Any]]", data.setdefault("files", {}))
    previous = files.get(name)
    keep = previous["backup"] if previous else backup_name
    files[name] = {"backup": keep, "new_hash": new_hash}
    data |= {"starts": 0, "invocation": None, "at": datetime.now(UTC).isoformat()}
    _write_marker(paths, data)


def confirm(paths: ProfilePaths) -> None:
    with contextlib.suppress(OSError):
        (paths.root / ".settings-backup" / MARKER).unlink()


def startable(paths: ProfilePaths) -> tuple[str, str] | None:
    """(kode, pesan) bila start akan gagal; None = aman. Sama dengan ExecStartPre: berkas dimuat
    dengan aturan `taos run`, lalu `taos doctor` offline (rahasia wajib, izin `.env`, dst.)."""
    try:
        config = parse_config(read_bytes(paths.config).decode("utf-8"))
    except (ConfigError, SettingsWriteError, UnicodeDecodeError) as exc:
        return "config_invalid", str(exc)[:300]
    if config.mode not in RUNNABLE_MODES:
        return "config_invalid", f"taos run cannot start mode {config.mode}"
    from taos.doctor import run_doctor  # noqa: PLC0415 - berat; hanya saat restart/penanda

    failed = [c for c in run_doctor(paths.name, live=False).checks if c.status == "fail"]
    if not failed:
        return None
    first = failed[0]
    code = DOCTOR_CODES.get(first.name, "doctor_failed")
    return code, f"taos doctor: {first.name}: {first.detail}"[:300]


def recover(paths: ProfilePaths, *, run_id: str | None = None) -> Recovery | None:
    data = _read_marker(paths)
    if data is None:
        return None
    files = _still_ours(paths, cast("dict[str, dict[str, Any]]", data.get("files", {})))
    if not files:
        confirm(paths)
        return None
    run_id = run_id or invocation()
    problem = startable(paths)
    starts = int(data.get("starts", 0))
    if problem is None and (starts == 0 or data.get("invocation") == run_id):
        _write_marker(paths, {**data, "files": files, "starts": max(starts, 1),
                              "invocation": run_id})  # fmt: skip
        return None
    reason = problem[1] if problem else "the previous start with this change did not complete"
    return _restore(paths, files, reason)


def _still_ours(paths: ProfilePaths, files: dict[str, dict[str, Any]]) -> dict[str, Any]:
    kept: dict[str, Any] = {}
    for name, entry in files.items():
        if name not in TRACKED:
            continue
        try:
            current = file_hash(read_bytes(paths.root / name))
        except SettingsWriteError:
            current = None
        if current == entry.get("new_hash"):
            kept[name] = entry
    return kept


def _restore(paths: ProfilePaths, files: dict[str, Any], reason: str) -> Recovery:
    restored: list[str] = []
    failed = cast("dict[str, Any]", files.get("config.yaml", {})).get("new_hash")
    for name, entry in files.items():
        backup_name = cast("dict[str, Any]", entry).get("backup")
        if not isinstance(backup_name, str):
            continue
        try:
            restore(paths.root / name, backup_name, mode=0o600 if name == ".env" else None)
            restored.append(backup_name)
        except (SettingsWriteError, OSError) as exc:
            _log.error("could not restore %s from %s: %s", name, backup_name, exc)
    confirm(paths)
    _log.error("settings rolled back (%s): restored %s", reason, ", ".join(restored) or "nothing")
    return Recovery(reason, tuple(restored), failed if isinstance(failed, str) else None)


def recover_and_record(paths: ProfilePaths, *, run_id: str | None = None) -> Recovery | None:
    """`recover` + baris audit `config_rolled_back` (gagal mencatat tidak menghalangi start)."""
    found = recover(paths, run_id=run_id)
    if found is None:
        return None
    from taos.settings.store import Record, SettingsStore  # noqa: PLC0415 - hanya saat rollback

    try:
        SettingsStore(paths.state_db).record(Record(
            "config_rolled_back", paths=tuple(found.restored),
            hashes=(found.failed_hash, None, None, None),
            backup=", ".join(found.restored) or None, detail=found.reason,
        ))  # fmt: skip
    except Exception:
        _log.exception("could not record the settings rollback")
    return found
