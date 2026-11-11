"""Permintaan HTTP keluar milik signer: tenggat total dan ukuran jawaban dibatasi (review L2).

Dipakai untuk quote acuan Jupiter dan RPC Solana (baca ALT). Jawaban dibaca bertahap: lewat batas
byte atau lewat tenggat = gagal. Tenggat diperiksa di antara potongan; satu potongan yang macet
dibatasi timeout baca httpx (sama dengan sisa tenggat saat permintaan dimulai), jadi waktu
terburuk < 2 x tenggat. Semua kegagalan menjadi `BoundedHttpError` dengan alasan pendek, termasuk
JSON bersarang terlalu dalam (RecursionError) di dalam batas byte (review L4).

Klien dibuat dengan `trust_env=False` (review L6): variabel proxy/CA/netrc di lingkungan proses
signer tidak boleh membelokkan atau menambah kredensial ke permintaan ini.
"""

import json
import time

import httpx


class BoundedHttpError(Exception):
    """Permintaan gagal, jawaban terlalu besar/lambat, atau isi bukan JSON."""


def make_client(timeout_s: float, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(timeout=timeout_s, transport=transport, trust_env=False)


def fetch_json(  # noqa: PLR0913 - semua keyword, satu titik keluar jaringan signer
    client: httpx.Client,
    method: str,
    url: str,
    *,
    timeout_s: float,
    max_bytes: int,
    params: dict[str, str] | None = None,
    body: object = None,
) -> object:
    deadline = time.monotonic() + timeout_s
    try:
        with client.stream(
            method, url, params=params, json=body, timeout=httpx.Timeout(timeout_s)
        ) as response:
            if response.status_code != httpx.codes.OK.value:
                raise BoundedHttpError(f"HTTP {response.status_code}")
            raw = _read(response, deadline, max_bytes)
    except httpx.HTTPError as exc:
        raise BoundedHttpError(type(exc).__name__) from None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):  # UnicodeDecodeError adalah ValueError
        raise BoundedHttpError("unreadable body") from None


def _read(response: httpx.Response, deadline: float, max_bytes: int) -> bytes:
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise BoundedHttpError("response too large")
    buffer = bytearray()
    for chunk in response.iter_bytes():
        buffer += chunk
        if len(buffer) > max_bytes:
            raise BoundedHttpError("response too large")
        if time.monotonic() > deadline:
            raise BoundedHttpError("deadline exceeded")
    return bytes(buffer)
