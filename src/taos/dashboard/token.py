"""Token dashboard dari berkas khusus `<profil>/dashboard.token` (B46, review #138 M3).

Dashboard sengaja TIDAK membaca `.env` profil: kebocoran proses dashboard tidak boleh membuka
kunci API venue/LLM. Berkas token wajib berkas biasa milik user proses ini, izin 600 atau lebih
ketat, dan dibuka dengan O_NOFOLLOW (symlink ditolak).
"""

import errno
import os
import stat
from pathlib import Path

from taos.config.profile import ProfilePaths
from taos.obs.logging import register_secret

TOKEN_FILE = "dashboard.token"  # noqa: S105 - nama berkas, bukan nilai
MIN_TOKEN_LENGTH = 20
_MAX_BYTES = 4096
# umask 077 lebih dulu: berkas tidak pernah sempat terbaca pihak lain sebelum chmod.
GENERATE_HINT = (
    "(umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > {path})"
)


class TokenFileError(Exception):
    """Berkas token tidak ada, tidak aman, atau isinya tidak layak."""


def token_path(paths: ProfilePaths) -> Path:
    return paths.root / TOKEN_FILE


def read_token(paths: ProfilePaths) -> str:
    path = token_path(paths)
    text = _read_private(path).strip()
    if not text:
        raise TokenFileError(f"{path} is empty; create it with: {GENERATE_HINT.format(path=path)}")
    if len(text) < MIN_TOKEN_LENGTH:
        raise TokenFileError(
            f"the token in {path} must be at least {MIN_TOKEN_LENGTH} characters;"
            f" create it with: {GENERATE_HINT.format(path=path)}"
        )
    register_secret(text)  # token tidak pernah boleh muncul di log
    return text


def _read_private(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise TokenFileError(
            f"{path} does not exist; the dashboard never runs without a token."
            f" Create it with: {GENERATE_HINT.format(path=path)}"
        ) from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise TokenFileError(f"{path} is a symlink; use a regular file") from None
        raise TokenFileError(f"cannot open {path}: {exc.strerror}") from None
    try:
        _check_private(path, os.fstat(fd))
        return os.read(fd, _MAX_BYTES).decode("utf-8")
    except UnicodeDecodeError:
        raise TokenFileError(f"{path} is not UTF-8 text") from None
    finally:
        os.close(fd)


def _check_private(path: Path, info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise TokenFileError(f"{path} is not a regular file")
    if info.st_uid != os.getuid():
        raise TokenFileError(f"{path} must be owned by the user running the dashboard")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise TokenFileError(f"{path} permissions are {mode:03o}; run: chmod 600 {path}")
