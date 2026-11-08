"""Transport tiruan untuk test riset: meniru jaringan sungguhan di belakang fetcher yang memin IP.

Fetcher mengirim permintaan ke IP yang sudah divalidasi dengan header Host berisi nama asli. Handler
test tetap menulis aturan berdasarkan nama host, jadi URL dikembalikan ke nama aslinya sebelum
handler dipanggil, dan body dikirim sebagai stream (seperti socket) agar `iter_raw` bekerja.
"""

from collections.abc import Callable

import httpx

Handler = Callable[[httpx.Request], httpx.Response]
PINNED: list[tuple[str, str, object]] = []  # (ip, host header, sni) dari permintaan terakhir


def transport(handler: Handler) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host", request.url.host)
        PINNED.append((request.url.host, host, request.extensions.get("sni_hostname")))
        named = httpx.Request(
            request.method, request.url.copy_with(host=host.split(":")[0]), headers=request.headers
        )
        response = handler(named)
        raw = b"".join(response.stream)  # type: ignore[arg-type]  # byte di kabel, sebelum dekompresi
        return httpx.Response(
            response.status_code, headers=response.headers, stream=httpx.ByteStream(raw)
        )

    return httpx.MockTransport(handle)
