#!/usr/bin/python3
"""tailscaled palsu untuk gladi bersih: hanya `GET /localapi/v0/whois?addr=<ip>:<port>`.

Socket unix milik root di /var/run/tailscale/tailscaled.sock (0666, seperti tailscaled asli),
jawaban berbentuk sama dengan Pi (kunci `Node`, `UserProfile`, `CapMap`). Peta alamat ->
identitas tetap (lihat PEERS); alamat lain dijawab 404 seperti tailscaled ("no match for IP:port").
Tiap permintaan dicatat ke stdout (journalctl -u rehearsal-tailscaled) agar check bisa melihat
bahwa dashboard benar-benar bertanya.
"""

import json
import os
import socketserver
import sys
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

SOCKET = "/var/run/tailscale/tailscaled.sock"


def _node(node_id: int, stable: str, name: str, tags: list[str] | None) -> dict[str, object]:
    node: dict[str, object] = {
        "ID": node_id,
        "StableID": stable,
        "Name": f"{name}.tail-rehearsal.ts.net.",
        "User": 1000 + node_id,
        "Addresses": [],
        "Online": True,
        "MachineAuthorized": True,
    }
    if tags:  # tailscaled menghilangkan `Tags` (omitempty) untuk node milik user
        node["Tags"] = tags
    return node


PEERS: dict[str, dict[str, object]] = {
    # Operator (ada di dashboard.operators).
    "100.101.1.2": {
        "Node": _node(1, "nOPERATOR1CNTRL", "operator-laptop", None),
        "UserProfile": {
            "ID": 1001,
            "LoginName": "test@example.com",
            "DisplayName": "Test Operator",
            "ProfilePicURL": "",
        },
        "CapMap": {},
    },
    # Anggota tailnet biasa (bukan operator): baca boleh, aksi 403 not_operator.
    "100.101.1.3": {
        "Node": _node(2, "nVIEWER22CNTRL", "viewer-phone", None),
        "UserProfile": {
            "ID": 1002,
            "LoginName": "viewer@example.com",
            "DisplayName": "Viewer",
            "ProfilePicURL": "",
        },
        "CapMap": {},
    },
    # Perangkat bertag: tidak pernah boleh beraksi (tagged_node).
    "100.101.1.4": {
        "Node": _node(3, "nTAGGED33CNTRL", "ci-runner", ["tag:ci"]),
        "UserProfile": {
            "ID": 1003,
            "LoginName": "tagged-devices",
            "DisplayName": "Tagged Devices",
            "ProfilePicURL": "",
        },
        "CapMap": {},
    },
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path != "/localapi/v0/whois":
            self._send(404, b"not found\n", "text/plain")
            return
        addr = parse_qs(url.query).get("addr", [""])[0]
        host = addr.rsplit(":", 1)[0].strip("[]")
        print(f"whois addr={addr}", flush=True)
        answer = PEERS.get(host)
        if answer is None:
            self._send(404, f"no match for IP:port {addr}\n".encode(), "text/plain")
            return
        self._send(200, json.dumps(answer).encode(), "application/json")

    def _send(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return

    # BaseHTTPRequestHandler memakai client_address[0] untuk log; socket unix tidak punya.
    def address_string(self) -> str:
        return "unix"


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main() -> int:
    os.makedirs(os.path.dirname(SOCKET), mode=0o755, exist_ok=True)
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    server = Server(SOCKET, Handler)
    os.chmod(SOCKET, 0o666)  # noqa: S103 - sama dengan tailscaled asli
    print(f"fake tailscaled listening on {SOCKET}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
