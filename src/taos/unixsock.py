"""Socket Unix bersama (RPC daemon dan signer): pembukaan atomik dan penutupan bersih.

`listen_unix`: path socket baru terlihat SETELAH chmod dan listen. Dulu socket di-bind langsung
ke path akhir, sehingga ada jendela di mana berkasnya sudah ada tetapi belum listen (klien
mendapat ECONNREFUSED, dan signer lain yang sedang start menganggapnya sisa signer mati lalu
menghapusnya) atau izinnya belum final. Socket di-bind ke nama sementara di folder yang sama,
lalu di-`link` ke path akhir: atomik dan tidak pernah menimpa berkas yang sudah ada.

`drain_and_close`: server yang menolak permintaan kebesaran berhenti membaca di tengah jalan.
Bila socket langsung ditutup sementara klien masih mengirim sisa permintaan, klien mendapat
EPIPE/ECONNRESET saat `sendall` dan tidak pernah membaca penolakan yang sudah dikirim. Sisa input
dibuang dulu, dengan batas waktu dan jumlah byte agar klien nakal tidak menahan slot server.
"""

import contextlib
import os
import secrets
import socket
import time
from pathlib import Path

LINGER_S = 1.0
LINGER_MAX_BYTES = 2 * 1024 * 1024
_CHUNK = 64 * 1024


def staging_path(path: Path) -> Path:
    # Nama pendek (7 byte) agar batas sun_path tidak lebih ketat daripada path akhir.
    return path.with_name(f".{secrets.token_hex(3)}")


def listen_unix(path: Path, *, mode: int, backlog: int) -> socket.socket:
    """Socket yang sudah listen dengan izin `mode` di `path`; FileExistsError bila path terisi."""
    staging = staging_path(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(str(staging))
        try:
            os.chmod(staging, mode)
            sock.listen(backlog)
            os.link(staging, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                staging.unlink()
    except OSError:
        sock.close()
        raise
    return sock


def send_request(sock: socket.socket, request: bytes) -> None:
    """`sendall` sisi klien yang tetap membiarkan jawaban dibaca bila server menutup lebih dulu.

    Server menjawab "busy" (atau "too large") lalu menutup tanpa membaca permintaan; `sendall`
    klien lalu mendapat EPIPE/ECONNRESET padahal jawabannya sudah ada di buffer terima. Pemanggil
    tetap membaca; bila memang tidak ada jawaban, pembacaan itulah yang gagal.
    """
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        sock.sendall(request)


def drain_and_close(conn: socket.socket) -> None:
    """Tutup sisi tulis, buang input yang tersisa sampai EOF atau batas, lalu tutup."""
    with contextlib.suppress(OSError):
        conn.shutdown(socket.SHUT_WR)
        deadline = time.monotonic() + LINGER_S
        drained = 0
        while drained < LINGER_MAX_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            conn.settimeout(remaining)
            chunk = conn.recv(_CHUNK)
            if not chunk:
                break
            drained += len(chunk)
    conn.close()
