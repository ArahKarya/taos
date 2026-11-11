"""Socket Unix bersama (RPC daemon dan signer): pembukaan atomik dan penutupan bersih.

`listen_unix`: path socket baru terlihat SETELAH chmod dan listen. Dulu socket di-bind langsung
ke path akhir, sehingga ada jendela di mana berkasnya sudah ada tetapi belum listen (klien
mendapat ECONNREFUSED, dan signer lain yang sedang start menganggapnya sisa signer mati lalu
menghapusnya) atau izinnya belum final. Socket di-bind (umask 077) ke nama sementara acak di
folder yang sama, lalu di-`link` ke path akhir: atomik dan tidak pernah menimpa berkas yang ada.
Pemanggil memegang kunci start untuk folder itu (`run.lock` daemon, `signer.lock` signer), jadi
socket sementara milik kita yang tertinggal pasti sisa start yang mati dan boleh disapu.

`drain_and_close`: server yang menolak permintaan kebesaran berhenti membaca di tengah jalan.
Bila socket langsung ditutup sementara klien masih mengirim sisa permintaan, klien mendapat
EPIPE/ECONNRESET saat `sendall` dan tidak pernah membaca penolakan yang sudah dikirim. Sisa input
dibuang dulu, dibatasi waktu (juga tenggat total koneksi) dan jumlah byte.
"""

import contextlib
import os
import re
import secrets
import socket
import stat
import time
from pathlib import Path

# sun_path: 104 byte di macOS, 108 di Linux (termasuk NUL); sisakan ruang.
MAX_SOCKET_PATH = 100
LINGER_S = 1.0
LINGER_MAX_BYTES = 2 * 1024 * 1024
_CHUNK = 64 * 1024
_STAGING_HEX = 16  # 64 bit acak
_STAGING_NAME = re.compile(rf"\.[0-9a-f]{{{_STAGING_HEX}}}")


class SocketPathTooLongError(ValueError):
    """Path socket (atau nama sementaranya) melebihi batas sun_path."""


def staging_path(path: Path) -> Path:
    return path.with_name(f".{secrets.token_hex(_STAGING_HEX // 2)}")


def check_path_length(path: Path) -> None:
    staging = path.with_name("." + "0" * _STAGING_HEX)
    longest = max(len(os.fsencode(path)), len(os.fsencode(staging)))
    if longest > MAX_SOCKET_PATH:
        raise SocketPathTooLongError(
            f"socket path too long for AF_UNIX ({longest} > {MAX_SOCKET_PATH} bytes, including"
            f" the temporary name); use a shorter TAOS_HOME: {path}"
        )


def listen_unix(path: Path, *, mode: int, backlog: int) -> socket.socket:
    """Socket yang sudah listen dengan izin `mode` di `path`; FileExistsError bila path terisi."""
    check_path_length(path)
    sweep_stale_staging(path.parent)
    staging = staging_path(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            _bind_private(sock, staging)
            os.chmod(staging, mode)
            sock.listen(backlog)
            os.link(staging, path, follow_symlinks=False)
            _verify_published(path, staging)
        finally:
            with contextlib.suppress(FileNotFoundError):
                staging.unlink()
    except OSError:
        sock.close()
        raise
    return sock


def _bind_private(sock: socket.socket, staging: Path) -> None:
    # umask hanya di sekitar bind: berkas thread lain di jendela ini paling-paling lebih ketat.
    previous = os.umask(0o077)
    try:
        sock.bind(str(staging))
    finally:
        os.umask(previous)


def _verify_published(path: Path, staging: Path) -> None:
    published, bound = path.lstat(), staging.lstat()
    same = (published.st_dev, published.st_ino) == (bound.st_dev, bound.st_ino)
    if not (stat.S_ISSOCK(published.st_mode) and same):
        raise OSError(f"{path} is not the socket just bound; refusing to use it")


def sweep_stale_staging(directory: Path) -> None:
    """Hapus socket sementara milik user ini yang tertinggal dari start yang mati."""
    for entry in directory.iterdir():
        if not _STAGING_NAME.fullmatch(entry.name):
            continue
        with contextlib.suppress(FileNotFoundError):
            info = entry.lstat()
            if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
                entry.unlink()


def send_request(sock: socket.socket, request: bytes) -> None:
    """`sendall` sisi klien yang tetap membiarkan jawaban dibaca bila server menutup lebih dulu.

    Server menjawab "busy" (atau "too large") lalu menutup tanpa membaca permintaan; `sendall`
    klien lalu mendapat EPIPE/ECONNRESET padahal jawabannya sudah ada di buffer terima. Pemanggil
    tetap membaca; bila memang tidak ada jawaban, pembacaan itulah yang gagal.
    """
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        sock.sendall(request)


def drain_and_close(conn: socket.socket, *, deadline: float | None = None) -> None:
    """Tutup sisi tulis, buang input tersisa sampai EOF, LINGER_S, atau `deadline`; lalu tutup."""
    end = time.monotonic() + LINGER_S
    if deadline is not None:
        end = min(end, deadline)
    with contextlib.suppress(OSError):
        if end > time.monotonic():
            conn.shutdown(socket.SHUT_WR)
            _discard_input(conn, end)
    conn.close()


def _discard_input(conn: socket.socket, end: float) -> None:
    drained = 0
    while drained < LINGER_MAX_BYTES:
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        conn.settimeout(remaining)
        chunk = conn.recv(_CHUNK)
        if not chunk:
            return
        drained += len(chunk)
