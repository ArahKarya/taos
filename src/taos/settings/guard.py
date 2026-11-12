"""Guard start (U4a, B61): perubahan config/`.env` dari web tidak pernah membuat daemon mati total.

Setiap penulisan web menambah satu entri di penanda `pending.json` (berkas, backup isi sebelum
tulisan itu, hash baru). Di setiap start (`taos config-recover` sebagai ExecStartPre pertama, dan
`taos run` sendiri) penanda diperiksa (review U4/U5 M3):

- berkas sudah diubah CLI sejak itu (hash beda) -> entri berkas itu dibuang (operator pemiliknya);
- berkas SEKARANG tidak bisa start menurut `file_problem` (parse/skema/kombinasi/mode, lalu
  pemeriksaan doctor offline yang deterministik untuk berkas: izin `.env`, rahasia wajib, kunci
  Hyperliquid, adapter live) -> `config.yaml` dipulihkan ke backup TERBARU yang bisa start, dengan
  setiap pengetatan berkas sekarang diterapkan ulang (`taos.settings.rollback`);
- selain itu TIDAK ADA yang dipulihkan, berapa kali pun start gagal: kegagalan sementara
  (jaringan, OOM, log, DB, crash runtime) bukan bukti berkasnya buruk, dan memulihkan karena itu
  diam-diam membatalkan pengetatan.

`.env` tidak pernah dikembalikan: rotasi dan penghapusan kunci selalu berlaku (kunci yang dicabut
tidak boleh kembali). Bila hanya `.env` yang membuat start gagal, guard mencatat
`config_rollback_skipped` dan tidak mengubah apa pun. `taos run` menghapus penanda (konfirmasi)
setelah runtime, penjadwal, dan socket berjalan.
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
from taos.config.schema import TaosConfig
from taos.doctor_types import CheckResult
from taos.settings import rollback
from taos.settings.files import (
    SettingsWriteError,
    atomic_replace,
    backup,
    backup_dir,
    file_hash,
    read_bytes,
)

_log = logging.getLogger("taos.settings")
MARKER = "pending.json"
RUNNABLE_MODES = frozenset({"paper", "shadow", "live_micro"})  # = taos.run.RUN_MODES (diuji)
TRACKED = ("config.yaml", ".env")
MAX_WRITES = 30
DOCTOR_CODES = {"config": "config_invalid", "secrets": "secrets_invalid",
                "env_permissions": "secrets_invalid"}  # fmt: skip
ENV_ONLY = (
    "the failing change is in .env, which is never rolled back (key rotations and removals always"
    " stand): set the missing secret from the web or a shell"
)
NO_CANDIDATE = (
    "no earlier web-written config.yaml starts without loosening a risk limit; fix config.yaml"
    " or .env from a shell"
)


@dataclass(frozen=True)
class Recovery:
    reason: str
    restored: tuple[str, ...]
    failed_hash: str | None
    rolled_back: bool = True
    new_hash: str | None = None
    diff: tuple[dict[str, object], ...] = ()
    skipped: str | None = None  # kenapa tidak dipulihkan (rolled_back False)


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


def _writes(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Entri penulisan, lama -> baru. Penanda format lama (`files`) tetap dihormati."""
    found = data.get("writes")
    if isinstance(found, list):
        return [cast("dict[str, Any]", w) for w in cast("list[object]", found)
                if isinstance(w, dict)]  # fmt: skip
    legacy = data.get("files")
    if not isinstance(legacy, dict):
        return []
    return [{"file": name, "backup": entry.get("backup"), "new_hash": entry.get("new_hash")}
            for name, entry in cast("dict[str, dict[str, Any]]", legacy).items()]  # fmt: skip


def mark(paths: ProfilePaths, name: str, backup_name: str | None, new_hash: str) -> None:
    """Catat SATU penulisan web (backup per tulisan, bukan hanya yang pertama sejak konfirmasi)."""
    data = _read_marker(paths) or {}
    write = {"file": name, "backup": backup_name, "new_hash": new_hash,
             "at": datetime.now(UTC).isoformat()}  # fmt: skip
    writes = [*_writes(data), write][-MAX_WRITES:]
    atomic_replace(_marker_path(paths), json.dumps({"v": 2, "writes": writes}).encode(),
                   mode=0o600)  # fmt: skip


def confirm(paths: ProfilePaths) -> None:
    with contextlib.suppress(OSError):
        (paths.root / ".settings-backup" / MARKER).unlink()


def startable(paths: ProfilePaths) -> tuple[str, str] | None:
    """(kode, pesan) bila start akan gagal; None = aman. Sama dengan ExecStartPre: berkas dimuat
    dengan aturan `taos run`, lalu `taos doctor` offline (rahasia wajib, izin `.env`, dst.).
    Dipakai sebelum restart dari web; BUKAN dasar rollback (lihat `file_problem`)."""
    loaded = _load(paths, None)
    if not isinstance(loaded, TaosConfig):
        return loaded
    from taos.doctor import run_doctor  # noqa: PLC0415 - berat; hanya saat restart

    return _first([c for c in run_doctor(paths.name, live=False).checks if c.status == "fail"])


def file_problem(paths: ProfilePaths, data: bytes | None = None) -> tuple[str, str] | None:
    """(kode, pesan) bila `config.yaml` (atau `data`) + `.env` SEKARANG tidak bisa start karena
    isi berkasnya: parse/skema/kombinasi/mode, lalu `doctor.mode_checks` (izin `.env`, rahasia
    wajib, kunci Hyperliquid, adapter live) — semuanya deterministik untuk berkas. Python, DB,
    folder log, TLS dashboard, dan semua pemeriksaan jaringan TIDAK termasuk: itu bukan bukti
    bahwa tulisan web merusak berkas."""
    loaded = _load(paths, data)
    if not isinstance(loaded, TaosConfig):
        return loaded
    from taos.doctor import mode_checks  # noqa: PLC0415 - berat; hanya saat penanda ada

    return _first([c for c in mode_checks(paths, loaded) if c.status == "fail"])


def _load(paths: ProfilePaths, data: bytes | None) -> TaosConfig | tuple[str, str]:
    try:
        raw = data if data is not None else read_bytes(paths.config)
        config = parse_config(raw.decode("utf-8"))
    except (ConfigError, SettingsWriteError, UnicodeDecodeError) as exc:
        return "config_invalid", str(exc)[:300]
    if config.mode not in RUNNABLE_MODES:
        return "config_invalid", f"taos run cannot start mode {config.mode}"
    return config


def _first(failed: list[CheckResult]) -> tuple[str, str] | None:
    if not failed:
        return None
    first = failed[0]
    code = DOCTOR_CODES.get(first.name, "doctor_failed")
    return code, f"taos doctor: {first.name}: {first.detail}"[:300]


def recover(paths: ProfilePaths) -> Recovery | None:
    """None = tidak ada yang perlu/boleh dilakukan; Recovery = dipulihkan atau dicatat dilewati."""
    data = _read_marker(paths)
    if data is None:
        return None
    writes = _still_ours(paths, _writes(data))
    if not writes:
        confirm(paths)
        return None
    problem = file_problem(paths)
    if problem is None:
        return None  # bisa start: kegagalan apa pun berikutnya bukan alasan untuk memulihkan
    found = _roll_back(paths, writes, problem[1])
    confirm(paths)  # dipulihkan, atau tidak ada kandidat: start berikutnya tidak mencoba lagi
    return found


def _still_ours(paths: ProfilePaths, writes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for name in TRACKED:
        mine = [w for w in writes if w.get("file") == name]
        if not mine:
            continue
        try:
            current = file_hash(read_bytes(paths.root / name))
        except SettingsWriteError:
            current = None
        if current == mine[-1].get("new_hash"):
            kept.extend(mine)
    return kept


def _roll_back(paths: ProfilePaths, writes: list[dict[str, Any]], reason: str) -> Recovery:
    try:
        broken: bytes | None = read_bytes(paths.config)
    except SettingsWriteError:
        broken = None
    failed = file_hash(broken) if broken is not None else None
    current = rollback.parsed(broken) if broken is not None else None
    names = [str(w["backup"]) for w in reversed(writes)
             if w.get("file") == "config.yaml" and isinstance(w.get("backup"), str)]  # fmt: skip
    for name in names:  # terbaru dulu: pengetatan web di antaranya tidak ikut hilang
        found = _candidate(paths, name, current)
        if found is None:
            continue
        if broken is not None:
            backup(paths.config, broken)  # berkas gagal tetap bisa diperiksa operator
        atomic_replace(paths.config, found.data)
        rows = tuple(rollback.diff(current, rollback.parsed(found.data)))
        _log.error("settings rolled back (%s): restored %s, kept tightenings %s", reason, name,
                   ", ".join(found.reapplied) or "none")  # fmt: skip
        return Recovery(reason, (name,), failed, True, file_hash(found.data), rows)
    why = NO_CANDIDATE if names else ENV_ONLY
    _log.error("settings NOT rolled back (%s): %s", reason, why)
    return Recovery(reason, (), failed, False, skipped=why)


def _candidate(
    paths: ProfilePaths, name: str, current: TaosConfig | None
) -> rollback.Candidate | None:
    if "/" in name or not name.startswith("config.yaml."):
        return None
    try:
        data = read_bytes(backup_dir(paths.root) / name)
    except (SettingsWriteError, OSError):
        return None
    found = rollback.candidate(data, name, current)
    if found is None or file_problem(paths, found.data) is not None:
        return None
    return found


def recover_and_record(paths: ProfilePaths) -> Recovery | None:
    """`recover` + baris audit `config_rolled_back` / `config_rollback_skipped` (gagal mencatat
    tidak menghalangi start)."""
    found = recover(paths)
    if found is None:
        return None
    from taos.settings.store import Record, SettingsStore  # noqa: PLC0415 - hanya saat rollback

    if found.rolled_back:
        record = Record("config_rolled_back", paths=tuple(str(r["path"]) for r in found.diff),
                        hashes=(found.failed_hash, found.new_hash, None, None),
                        backup=", ".join(found.restored) or None, diff=list(found.diff),
                        detail=found.reason)  # fmt: skip
    else:
        record = Record("config_rollback_skipped", hashes=(found.failed_hash, None, None, None),
                        detail=f"{found.skipped} ({found.reason})")  # fmt: skip
    try:
        SettingsStore(paths.state_db).record(record)
    except Exception:
        _log.exception("could not record the settings rollback")
    return found
