"""LocalAPI palsu harus menjawab seperti tailscaled: tanpa bergantung pada GIL proses test.

Regresi flaky `identity_unavailable` di `-n auto`: fake lama berupa thread di proses test,
sehingga saat proses itu sibuk (dashboard + daemon + desk berebut GIL) jawabannya telat > 1 s dan
klien whois menyerah. tailscaled sungguhan adalah proses Go terpisah.
"""

import os
import socket
import subprocess
import sys
import time

from taos.tailnet.whois import TIMEOUT_S, socket_lookup
from tests.fake_localapi import fake_localapi, whois_body

REQUEST = (
    b"GET /localapi/v0/whois?addr=100.64.0.1%3A1 HTTP/1.1\r\n"
    b"Host: local-tailscaled.sock\r\nConnection: close\r\n\r\n"
)


def _hold_gil(seconds: float) -> None:
    """`sum(range(n))` berjalan di C tanpa melepas GIL: tidak ada thread Python lain yang jalan."""
    probe = 2_000_000
    start = time.perf_counter()
    sum(range(probe))
    rate = probe / max(time.perf_counter() - start, 1e-6)
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        sum(range(int(rate * (deadline - time.perf_counter())) + 1))


# Klien produksi di proses lain: ia mulai bertanya saat proses test sudah membeku memegang GIL.
CLIENT = """
import os, sys, time
from pathlib import Path
from taos.tailnet.whois import WhoisError, socket_lookup
time.sleep(float(sys.argv[2]))
try:
    print(socket_lookup(Path(sys.argv[1]), owner_uid=os.getuid())("100.64.0.1", 1).login)
except WhoisError as exc:
    print(exc)
"""


def test_fake_answers_while_the_test_process_holds_the_gil() -> None:
    with fake_localapi() as api:
        api.set("100.64.0.1", whois_body())
        client = subprocess.Popen(  # noqa: S603 - interpreter test sendiri
            [sys.executable, "-c", CLIENT, str(api.path), "0.5"],
            stdout=subprocess.PIPE, text=True,
        )  # fmt: skip
        # Membeku 0.5 s (tunda klien) + batas whois 1 s + cadangan start interpreter.
        _hold_gil(0.5 + TIMEOUT_S + 1.5)
        out, _ = client.communicate(timeout=30)
    assert out.strip() == "alice@example.com", out


def test_fake_survives_clients_that_give_up_early() -> None:
    """Klien yang menutup sebelum jawaban (timeout-nya) tidak merusak permintaan berikutnya."""
    with fake_localapi() as api:
        api.set("100.64.0.1", whois_body())
        for _ in range(20):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.connect(str(api.path))
                sock.sendall(REQUEST[:20])  # setengah permintaan lalu tutup
        lookup = socket_lookup(api.path, owner_uid=os.getuid())
        assert all(lookup("100.64.0.1", 1).login for _ in range(20))
