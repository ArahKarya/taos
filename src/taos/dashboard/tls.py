"""TLS opsional dashboard (B58): browser ponsel memaksa https, jadi dashboard bisa bicara TLS.

Akses tetap HANYA lewat Tailscale (bind loopback/Tailscale tidak berubah); TLS di sini karena
browser memintanya, bukan untuk membuka dashboard ke publik. Pemeriksaan saat start (fail-closed):
berkas ada, berkas biasa (bukan symlink), kunci hanya bisa dibaca user layanan (0600/0400, milik
user ini), sertifikat dan kunci cocok, sertifikat belum kedaluwarsa. Peringatan (tidak gagal):
kedaluwarsa dalam 14 hari, nama sertifikat tidak mencakup `dashboard.allowed_hosts`.
Pembaruan sertifikat tanpa restart: mtime dicek paling sering sekali semenit; berkas baru yang
rusak tidak dipakai (konteks lama tetap) dan dicatat sebagai error. Isi kunci tidak pernah dicetak.
"""

import logging
import os
import ssl
import stat
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.x509.oid import NameOID

_log = logging.getLogger("taos.dashboard")
EXPIRY_WARNING = timedelta(days=14)
RELOAD_CHECK_S = 60.0


class TlsError(Exception):
    """Sertifikat/kunci tidak layak dipakai; dashboard menolak start."""


@dataclass(frozen=True)
class TlsFiles:
    cert: Path
    key: Path


def _regular(path: Path, what: str) -> os.stat_result:
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise TlsError(f"{what} {path} does not exist") from None
    except OSError as exc:
        raise TlsError(f"cannot read {what} {path}: {exc.strerror}") from None
    if stat.S_ISLNK(info.st_mode):
        raise TlsError(f"{what} {path} is a symlink; point the config at the real file")
    if not stat.S_ISREG(info.st_mode):
        raise TlsError(f"{what} {path} is not a regular file")
    return info


def _check_key_permissions(path: Path, info: os.stat_result, owner: int | None = None) -> None:
    if info.st_uid != (os.geteuid() if owner is None else owner):
        raise TlsError(f"TLS key {path} must be owned by the user running the dashboard")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise TlsError(f"TLS key {path} permissions are {mode:03o}; run: chmod 600 {path}")


def _load_cert(path: Path) -> x509.Certificate:
    try:
        return x509.load_pem_x509_certificate(path.read_bytes())
    except (OSError, ValueError):
        raise TlsError(f"TLS certificate {path} is not a readable PEM certificate") from None


def _context(files: TlsFiles) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.options |= ssl.OP_NO_COMPRESSION | ssl.OP_CIPHER_SERVER_PREFERENCE
    try:
        context.load_cert_chain(str(files.cert), str(files.key))
    except (ssl.SSLError, OSError):
        # Pesan OpenSSL bisa menyebut isi; cukup katakan apa yang salah.
        raise TlsError(
            f"TLS certificate {files.cert} and key {files.key} do not match or cannot be loaded"
        ) from None
    return context


def cert_names(cert: x509.Certificate) -> tuple[str, ...]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        names = [str(n).lower() for n in san.value.get_values_for_type(x509.DNSName)]
    except x509.ExtensionNotFound:
        names = []
    if not names:
        names = [
            str(a.value).lower() for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        ]
    return tuple(names)


def _covers(pattern: str, host: str) -> bool:
    if pattern.startswith("*."):
        head, _, rest = host.partition(".")
        return bool(head) and rest == pattern[2:]
    return pattern == host


@dataclass(frozen=True)
class TlsCheck:
    context: ssl.SSLContext
    not_after: datetime
    names: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class TlsInfo:
    not_after: datetime
    names: tuple[str, ...]
    warnings: tuple[str, ...]


def inspect(
    files: TlsFiles,
    *,
    now: datetime,
    allowed_hosts: Sequence[str] = (),
    key_owner: int | None = None,
) -> TlsInfo:
    """Pemeriksaan tanpa membaca kunci: berkas, pemilik/izin kunci (`key_owner`, bawaan user
    ini), masa berlaku, dan nama. Dipakai `taos doctor` saat kunci milik user dashboard lain."""
    _regular(files.cert, "TLS certificate")
    _check_key_permissions(files.key, _regular(files.key, "TLS key"), key_owner)
    cert = _load_cert(files.cert)
    not_after = cert.not_valid_after_utc
    if not_after <= now:
        raise TlsError(f"TLS certificate {files.cert} expired on {not_after.date().isoformat()}")
    if cert.not_valid_before_utc > now:
        raise TlsError(f"TLS certificate {files.cert} is not valid yet")
    names = cert_names(cert)
    warnings: list[str] = []
    if not_after - now <= EXPIRY_WARNING:
        warnings.append(f"TLS certificate expires on {not_after.date().isoformat()}; renew it")
    hosts = [h.lower() for h in allowed_hosts]
    if hosts and not any(_covers(n, h) for n in names for h in hosts):
        warnings.append(
            f"TLS certificate names ({', '.join(names) or 'none'}) do not cover any of"
            f" dashboard.allowed_hosts ({', '.join(hosts)}); browsers will warn"
        )
    return TlsInfo(not_after, names, tuple(warnings))


def check(files: TlsFiles, *, now: datetime, allowed_hosts: Sequence[str] = ()) -> TlsCheck:
    """Semua pemeriksaan start; gagal = `TlsError` berpesan jelas (tanpa isi kunci)."""
    info = inspect(files, now=now, allowed_hosts=allowed_hosts)
    return TlsCheck(_context(files), info.not_after, info.names, info.warnings)


def _mtimes(files: TlsFiles) -> tuple[int, int]:
    try:
        return files.cert.stat().st_mtime_ns, files.key.stat().st_mtime_ns
    except OSError:
        return (-1, -1)


@dataclass
class TlsProvider:
    """Konteks TLS yang dipakai tiap handshake baru; dimuat ulang saat berkas berubah."""

    files: TlsFiles
    allowed_hosts: tuple[str, ...] = ()
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], datetime] = lambda: datetime.now(UTC)
    check_every_s: float = RELOAD_CHECK_S
    _current: TlsCheck | None = None
    _mtime: tuple[int, int] = (0, 0)
    _checked: float = 0.0
    _last_error: str | None = None
    _reloaded_at: datetime | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self) -> TlsCheck:
        found = check(self.files, now=self.wall(), allowed_hosts=self.allowed_hosts)
        with self._lock:
            self._current, self._mtime, self._checked = found, _mtimes(self.files), self.clock()
        return found

    def __call__(self) -> ssl.SSLContext:
        with self._lock:
            if self._current is None:
                raise TlsError("TLS provider not started")
            if self.clock() - self._checked >= self.check_every_s:
                self._checked = self.clock()
                self._maybe_reload()
            return self._current.context

    def _maybe_reload(self) -> None:
        mtime = _mtimes(self.files)
        if mtime == self._mtime:
            return
        self._mtime = mtime
        try:
            fresh = check(self.files, now=self.wall(), allowed_hosts=self.allowed_hosts)
        except TlsError as exc:
            _log.error("TLS reload failed, keeping the previous certificate: %s", exc)
            self._last_error = str(exc)
            return
        self._current = fresh
        self._last_error = None
        self._reloaded_at = self.wall()
        _log.info("TLS certificate reloaded (valid until %s)", fresh.not_after.date().isoformat())
        for warning in fresh.warnings:
            _log.warning("%s", warning)

    def health(self) -> dict[str, object]:
        """Kesehatan TLS untuk `/api/v1/session` dan doctor: masa berlaku + error muat ulang."""
        with self._lock:
            current, error, reloaded = self._current, self._last_error, self._reloaded_at
        if current is None:
            return {"not_after": None, "days_left": None, "last_reload_error": error,
                    "last_reload_at": None}  # fmt: skip
        left = current.not_after - self.wall()
        return {
            "not_after": current.not_after.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "days_left": left.days,
            "last_reload_error": error,
            "last_reload_at": reloaded.isoformat().replace("+00:00", "Z") if reloaded else None,
        }
