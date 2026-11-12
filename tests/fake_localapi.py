"""LocalAPI tailscaled palsu di socket unix (U3): menjawab `GET /localapi/v0/whois?addr=...`.

Bentuk jawaban mengikuti `apitype.WhoIsResponse` tailscaled (Node + UserProfile + CapMap).

Server berjalan di PROSES TERPISAH, seperti tailscaled sungguhan. Versi lama berupa thread di
proses test sehingga berebut GIL dengan dashboard, daemon, dan desk di proses yang sama; di
`-n auto` yang padat satu jawaban bisa telat > 1 s (`TIMEOUT_S` klien), klien menyerah, server
menulis ke socket yang sudah ditutup (`BrokenPipeError`, "Exception occurred during processing
of request from"), dan aksi ditolak `identity_unavailable`. Itu kegagalan buatan test: tailscaled
asli tidak memerlukan GIL proses dashboard. Jawaban dan log permintaan dibagi lewat berkas di
folder socket (ditulis atomik), jadi `set`/`clear`/`requests` tetap bekerja dari proses test.
"""

import base64
import json
import os
import select
import shutil
import socketserver
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, unquote, urlsplit

ANSWERS = "answers.json"
REQUESTS = "requests.jsonl"
READY = b"ready\n"
START_TIMEOUT_S = 30.0


def not_local(_peer: str, _local: str | None) -> bool:
    """Seam `local_peer` untuk test HTTP: klien test selalu 127.0.0.1, bukan peer tailnet."""
    return False


def whois_body(  # noqa: PLR0913 - satu argumen per kolom jawaban
    login: str = "alice@example.com",
    *,
    display: str = "Alice",
    node: str = "alice-phone",
    node_id: str = "nX1yZ2CNTRL",
    tags: tuple[str, ...] = (),
    address: str = "100.101.102.103",
) -> dict[str, object]:
    return {
        "Node": {
            "ID": 1234567, "StableID": node_id, "Name": f"{node}.tail1234.ts.net.",
            "ComputedName": node, "Addresses": [f"{address}/32"], "Tags": list(tags),
        },
        "UserProfile": {
            "ID": 42, "LoginName": "tagged-devices" if tags else login,
            "DisplayName": "tagged-devices" if tags else display, "ProfilePicURL": "",
        },
        "CapMap": {},
    }  # fmt: skip


def _encode(status: int, body: object) -> dict[str, object]:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return {"status": status, "body": base64.b64encode(raw).decode()}


@dataclass
class FakeLocalApi:
    """Pegangan proses test atas server palsu; `path` = socket, `folder` = berkas bersama."""

    path: Path
    folder: Path
    pid: int = 0
    # IP peer -> jawaban. IP tanpa entri = 404 seperti tailscaled ("no match for IP").
    _answers: dict[str, dict[str, object]] = field(default_factory=dict[str, dict[str, object]])
    _final: list[dict[str, str]] | None = None

    def set(self, ip: str, body: object, status: int = 200) -> None:
        self._answers = {**self._answers, ip: _encode(status, body)}
        self._publish()

    def clear(self) -> None:
        self._answers = {}
        self._publish()

    @property
    def requests(self) -> list[dict[str, str]]:
        if self._final is not None:
            return list(self._final)
        return _read_requests(self.folder)

    def _publish(self) -> None:
        tmp = self.folder / f"{ANSWERS}.tmp"
        tmp.write_text(json.dumps(self._answers), encoding="utf-8")
        os.replace(tmp, self.folder / ANSWERS)  # atomik: server tidak pernah membaca setengah

    def freeze(self) -> None:
        self._final = _read_requests(self.folder)


def _read_requests(folder: Path) -> list[dict[str, str]]:
    try:
        text = (folder / REQUESTS).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [cast("dict[str, str]", json.loads(line)) for line in text.splitlines() if line]


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    # Bawaan socketserver = 5; di macOS antrean penuh = ECONNREFUSED seketika (whois gagal).
    # tailscaled (Go) memakai somaxconn, jadi fake menampung lonjakan yang sama.
    request_queue_size = 128
    folder: Path

    def handle_error(self, request: object, client_address: object) -> None:
        if isinstance(sys.exc_info()[1], ConnectionError):
            return  # klien menutup lebih dulu (timeout-nya); tailscaled juga diam saja
        super().handle_error(request, client_address)  # pyright: ignore[reportArgumentType]


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        folder = cast("_Server", self.server).folder
        url = urlsplit(self.path)
        addr = unquote(parse_qs(url.query).get("addr", [""])[0])
        entry = {"path": url.path, "addr": addr, "host": self.headers.get("Host", "")}
        with (folder / REQUESTS).open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")  # sebelum menjawab: test membacanya sesudahnya
        ip = addr.rsplit(":", 1)[0].strip("[]")
        status, raw = 404, json.dumps("no match for IP:port").encode()
        answer = _load_answers(folder).get(ip)
        if answer is not None:
            status, raw = int(str(answer["status"])), base64.b64decode(str(answer["body"]))
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:
        pass

    def address_string(self) -> str:
        return "unix"


def _load_answers(folder: Path) -> dict[str, dict[str, object]]:
    try:
        text = (folder / ANSWERS).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return cast("dict[str, dict[str, object]]", json.loads(text))


def serve(folder: Path) -> None:
    """Badan proses anak: bind + listen dulu, baru umumkan siap (tidak ada jendela ECONNREFUSED)."""
    server = _Server(str(folder / "tailscaled.sock"), _Handler)
    server.folder = folder
    sys.stdout.buffer.write(READY)
    sys.stdout.buffer.flush()
    server.serve_forever()


def _wait_ready(proc: "subprocess.Popen[bytes]") -> None:
    stdout = proc.stdout
    assert stdout is not None
    ready, _, _ = select.select([stdout], [], [], START_TIMEOUT_S)
    line = stdout.readline() if ready else b""
    if line != READY:
        proc.kill()
        proc.wait()
        raise RuntimeError(f"fake LocalAPI did not start (got {line!r})")


@contextmanager
def fake_localapi() -> Iterator[FakeLocalApi]:
    folder = Path(tempfile.mkdtemp(prefix="ts", dir="/tmp"))
    api = FakeLocalApi(folder / "tailscaled.sock", folder)
    proc = subprocess.Popen(  # noqa: S603 - interpreter + berkas ini sendiri
        [sys.executable, "-I", __file__, str(folder)], stdout=subprocess.PIPE
    )
    try:
        _wait_ready(proc)
        api.pid = proc.pid
        yield api
    finally:
        api.freeze()
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
