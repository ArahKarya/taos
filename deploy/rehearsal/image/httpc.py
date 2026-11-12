#!/usr/bin/python3
"""Klien HTTPS gladi bersih: satu permintaan dari alamat sumber tertentu, hasil JSON ke stdout.

Dijalankan oleh checks.py di netns `tailnet-client` (`ip netns exec tailnet-client python3
httpc.py '<spec>'`) agar alamat peer yang dilihat dashboard benar-benar 100.101.1.x / 192.168.x.
Spec: {"src", "method", "path", "body" (objek|null), "headers" (objek), "timeout"}.
Hasil: {"status", "headers", "json"|null, "text", "error"|null}; `error` = koneksi gagal/ditutup
tanpa jawaban HTTP (yang diharapkan untuk peer yang ditolak).
"""

import http.client
import json
import socket
import ssl
import sys

HOST = "pi.tail-rehearsal.ts.net"
PORT = 8443
PI_IP = "100.100.1.1"
CA = "/etc/taos-rehearsal/dashboard-ca.pem"


def request(spec: dict[str, object]) -> dict[str, object]:
    context = ssl.create_default_context(cafile=CA)
    timeout = float(spec.get("timeout", 15))  # type: ignore[arg-type]
    conn = http.client.HTTPSConnection(HOST, PORT, timeout=timeout, context=context)
    body = spec.get("body")
    data = None if body is None else json.dumps(body).encode()
    headers = {"Host": f"{HOST}:{PORT}", **dict(spec.get("headers") or {})}  # type: ignore[arg-type]
    if data is not None:
        headers.setdefault("Content-Type", "application/json")
    try:
        # Sambung ke IP Pi dari alamat sumber `src`; SNI + verifikasi nama memakai nama MagicDNS
        # (seperti `curl --resolve`).
        sock = socket.create_connection((PI_IP, PORT), timeout, (str(spec["src"]), 0))
        conn.sock = context.wrap_socket(sock, server_hostname=HOST)
        conn.request(str(spec.get("method", "GET")), str(spec["path"]), body=data, headers=headers)
        response = conn.getresponse()
        raw = response.read()
    except (OSError, http.client.HTTPException) as exc:
        return {
            "status": None,
            "headers": {},
            "json": None,
            "text": "",
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        conn.close()
    text = raw.decode("utf-8", "replace")
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    return {
        "status": response.status,
        "headers": dict(response.getheaders()),
        "json": parsed,
        "text": text[:2000],
        "error": None,
    }


if __name__ == "__main__":
    print(json.dumps(request(json.loads(sys.argv[1]))))
