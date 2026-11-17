"""Lokasi profil di `TAOS_HOME` dan `taos init`."""

import contextlib
import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from importlib import resources
from pathlib import Path, PurePath
from typing import cast

from pydantic import BaseModel

from taos.config.schema import TaosConfig
from taos.config.secrets import KNOWN_SECRETS
from taos.journal import db

TAOS_HOME_ENV = "TAOS_HOME"
_PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_PRIVATE_DIR = 0o700
_PRIVATE_FILE = 0o600
# Tulis-grup atau bit dunia apa pun = bukan privat; baca/masuk grup (0750, 2750) boleh.
_NOT_PRIVATE = stat.S_IWGRP | stat.S_IRWXO


class ProfileError(Exception):
    pass


class ProfileExistsError(ProfileError):
    pass


@dataclass(frozen=True)
class ProfilePaths:
    name: str
    root: Path

    @property
    def config(self) -> Path:
        return self.root / "config.yaml"

    @property
    def env(self) -> Path:
        return self.root / ".env"

    @property
    def trades_db(self) -> Path:
        return self.root / "trades.db"

    @property
    def state_db(self) -> Path:
        return self.root / "state.db"

    @property
    def market_db(self) -> Path:
        return self.root / "market.duckdb"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def skills(self) -> Path:
        return self.root / "skills"


@dataclass(frozen=True)
class InitResult:
    paths: ProfilePaths
    backup: Path | None


def default_taos_home() -> Path:
    return Path.home() / ".taos"


def taos_home() -> Path:
    override = os.environ.get(TAOS_HOME_ENV)
    return Path(override).expanduser() if override else default_taos_home()


def profile_paths(name: str) -> ProfilePaths:
    if not _PROFILE_NAME.fullmatch(name):
        raise ProfileError(
            f"invalid profile name {name!r}: use 1-64 chars of a-z, 0-9, '-' or '_', "
            "starting with a letter or digit"
        )
    return ProfilePaths(name=name, root=taos_home() / "profiles" / name)


def init_profile(name: str, *, force: bool = False) -> InitResult:
    """Buat profil lengkap. Profil yang sudah ada hanya ditimpa dengan `force`, setelah dibackup."""
    paths = profile_paths(name)
    if paths.root.exists() and not force:
        raise ProfileExistsError(
            f"profile '{name}' already exists at {paths.root}; "
            "use --force to back it up and reinitialise"
        )
    parent = paths.root.parent
    _make_private_dir(taos_home())
    _make_private_dir(parent)
    _ensure_hub_dirs()
    # Dibangun di folder sementara lalu di-rename; init gagal tak meninggalkan profil setengah.
    staging = Path(tempfile.mkdtemp(prefix=f".{name}.init-", dir=parent))
    backup: Path | None = None
    try:
        _populate(ProfilePaths(name=name, root=staging))
        backup = _backup(paths) if paths.root.exists() else None
        staging.rename(paths.root)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        if backup is not None and not paths.root.exists():
            backup.rename(paths.root)  # pertukaran gagal: kembalikan profil lama
        raise
    return InitResult(paths=paths, backup=backup)


def _populate(paths: ProfilePaths) -> None:
    paths.root.chmod(_PRIVATE_DIR)
    paths.logs.mkdir(mode=_PRIVATE_DIR)
    _copy_example_strategies(paths.skills)
    paths.config.write_text(render_default_config(), encoding="utf-8")
    _write_private(paths.env, _env_template())
    databases: tuple[tuple[Path, db.DatabaseKind], ...] = (
        (paths.trades_db, "trades"),
        (paths.state_db, "state"),
    )
    for path, kind in databases:
        db.open_database(path, kind).close()


def _copy_example_strategies(target: Path) -> None:
    """Strategi contoh dari paket (status `draft`: tidak berjalan sampai operator mengaktifkan)."""
    target.mkdir(mode=_PRIVATE_DIR)
    examples = resources.files("taos.skills.examples")
    for entry in examples.iterdir():
        skill = entry.joinpath("SKILL.md")
        if entry.is_dir() and skill.is_file():
            folder = target / entry.name
            folder.mkdir(mode=_PRIVATE_DIR)
            (folder / "SKILL.md").write_text(skill.read_text("utf-8"), encoding="utf-8")


def _backup(paths: ProfilePaths) -> Path:
    backups = taos_home() / "backups" / "profiles"
    _make_private_dir(backups)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = backups / f"{paths.name}-{stamp}"
    paths.root.rename(target)
    return target


def _ensure_hub_dirs() -> None:
    """`TAOS_HOME/data/market` (Data Hub, dibagi semua profil): dibuat privat bila belum ada.

    Yang sudah ada (mis. hasil `provision-dashboard-user.sh`, 2750 bergrup taos-ui) tidak diubah."""
    for folder in (taos_home() / "data", taos_home() / "data" / "market"):
        with contextlib.suppress(FileExistsError):
            folder.mkdir(mode=_PRIVATE_DIR)


def _current_uid() -> int:
    return os.geteuid()


def _make_private_dir(path: Path) -> None:
    """Folder baru: 0700. Folder yang SUDAH ada dan cukup privat (milik user ini, tanpa tulis-grup
    dan tanpa bit dunia) dibiarkan: provisi Pi memasang 0750 bergrup taos-ui supaya dashboard
    (taos-dash) bisa membaca; `taos init` yang mengencangkannya ke 0700 membuat dashboard 503.
    Folder yang terbuka untuk dunia, bisa ditulis grup, atau tak bisa dipakai pemiliknya tetap
    dijadikan 0700 (tidak pernah melonggarkan); folder milik user lain ditolak, bukan di-chmod."""
    try:
        path.mkdir(mode=_PRIVATE_DIR, parents=True)
    except FileExistsError:
        _check_existing_dir(path)
        return
    path.chmod(_PRIVATE_DIR)  # mkdir tunduk pada umask; pastikan persis 0700


def _check_existing_dir(path: Path) -> None:
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise ProfileError(f"{path} exists and is not a directory")
    if info.st_uid != _current_uid():
        raise ProfileError(
            f"{path} is owned by uid {info.st_uid}, not the current user; run taos as its owner"
        )
    mode = stat.S_IMODE(info.st_mode)
    # Pemilik tanpa rwx (mis. 0500) juga diperbaiki ke 0700: hanya mengencangkan/memulihkan.
    if mode & _NOT_PRIVATE or mode & stat.S_IRWXU != stat.S_IRWXU:
        path.chmod(_PRIVATE_DIR)


def _write_private(path: Path, text: str) -> None:
    # Dibuat langsung dengan izin 600, tidak pernah sempat terbaca pihak lain.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _PRIVATE_FILE)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    path.chmod(_PRIVATE_FILE)


def _env_template() -> str:
    lines = [
        "# Rahasia profil TAOS. Hanya kunci di bawah ini yang diizinkan; izin file wajib 600.",
        "# Jangan menaruh pengaturan di sini; gunakan config.yaml.",
        *(f"{key}=" for key in KNOWN_SECRETS),
    ]
    return "\n".join(lines) + "\n"


# --- render config.yaml dengan komentar -------------------------------------------------------


def render_default_config() -> str:
    header = [
        "# Config profil TAOS. Semua angka bisa diubah operator; agent tidak punya akses.",
        "# Persentase dihitung dari equity_allocation. Validasi: taos doctor --profile <nama>.",
    ]
    return "\n".join([*header, *_render_model(TaosConfig(), 0)]) + "\n"


def _render_model(model: BaseModel, depth: int) -> list[str]:
    lines: list[str] = []
    pad = "  " * depth
    for name, info in type(model).model_fields.items():
        value: object = getattr(model, name)
        comment = info.description or name
        if isinstance(value, BaseModel):
            lines.append(f"{pad}{name}:  # {comment}")
            lines.extend(_render_model(value, depth + 1))
        elif isinstance(value, dict):
            mapping = cast("dict[str, object]", value)
            if mapping:
                lines.append(f"{pad}{name}:  # {comment}")
                lines.extend(_render_mapping(mapping, depth + 1))
            else:
                lines.append(f"{pad}{name}: {{}}  # {comment}")
        else:
            lines.append(f"{pad}{name}: {_scalar(value)}  # {comment}")
    return lines


def _render_mapping(mapping: dict[str, object], depth: int) -> list[str]:
    lines: list[str] = []
    pad = "  " * depth
    for key, value in mapping.items():
        if isinstance(value, BaseModel):
            lines.append(f"{pad}{key}:  # {key}")
            lines.extend(_render_model(value, depth + 1))
        else:
            lines.append(f"{pad}{key}: {_scalar(value)}  # {key}")
    return lines


def _scalar(value: object) -> str:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, tuple):
        return json.dumps(list(cast("tuple[object, ...]", value)))
    if isinstance(value, PurePath):
        return json.dumps(str(value))
    # JSON untuk bool/None/int/str adalah scalar YAML yang valid dan aman dari karakter khusus.
    return json.dumps(value)
