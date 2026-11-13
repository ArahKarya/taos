"""B65 §5: integrasi dengan Chromium sungguhan; dilewati bila tidak ada browser.

Halaman disajikan server HTTP lokal di 127.0.0.1 dengan nama `page.test`. Nama itu hanya dikenal
resolver penjaga TAOS (bukan DNS Chromium: `--host-resolver-rules` bawaan peluncur membuat semua
nama gagal di Chromium), jadi halaman yang terbuka membuktikan Chromium tidak me-resolve sendiri
dan semua lalu lintas lewat proxy egress. Alamat non-publik HANYA bisa dipakai lewat izin test
eksplisit untuk SATU titik akhir (alamat, port) server halaman; port loopback lain (WebSocket,
gambar) tetap ditolak. Penjaga alamat privat tanpa izin diuji di tests/unit/research/browser.
"""

import fcntl
import os
import socket
import subprocess
import threading
import time
from collections.abc import Iterable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from taos.research.browser.hosts import AddressGuard, HostAllowlist, UrlPolicy
from taos.research.browser.launch import (
    HOST_RESOLVER_RULES,
    BrowserProcess,
    browser_slot,
    find_chromium,
)
from taos.research.browser.proxy import EgressProxy
from taos.research.browser.runner import Limits, chromium_factory
from taos.research.browser.session import run_steps
from taos.research.browser.steps import parse_steps
from taos.research.errors import ResearchError

CHROMIUM = find_chromium(os.environ.get("TAOS_TEST_CHROMIUM"))
pytestmark = pytest.mark.skipif(CHROMIUM is None, reason="no Chromium/Chrome on this machine")

INDEX = b"""<!doctype html><html><head><title>Listing board</title></head><body>
<h1>Static heading</h1>
<p id="late">waiting</p>
<a href="/next.html">Next page</a>
<a href="https://blocked.example/x">Elsewhere</a>
<div style="display:none">hidden secret text</div>
<div style="height:4000px"></div>
<p>Far below the fold</p>
<script>
window.addEventListener('load', () => {
  setTimeout(() => { document.getElementById('late').textContent = 'rendered-by-javascript'; }, 50);
  fetch('/api', {method: 'POST', body: 'leak'}).catch(() => {});
  navigator.sendBeacon && navigator.sendBeacon('/beacon', 'leak');
});
</script></body></html>"""
NEXT = b"<!doctype html><title>Second</title><p>second page body</p>"
FORM = b"""<!doctype html><title>Form</title><form id="f" method="post" action="/submit">
<input name="a" value="1"></form><p>form page</p>
<script>window.addEventListener('load', () => document.getElementById('f').submit());</script>"""
ESCAPE = b"""<!doctype html><title>Escape</title><p>escape page</p>
<script>window.addEventListener('load', () => { location.href = 'https://blocked.example/'; });
</script>"""
PAGES = {"/index.html": INDEX, "/next.html": NEXT, "/form.html": FORM, "/escape.html": ESCAPE}
PROBE = """<!doctype html><title>Probe</title><p id="s">probe page</p>
<script>
window.addEventListener('load', () => {{
  try {{ new WebSocket('ws://127.0.0.1:{ws}/socket'); }} catch (e) {{}}
  try {{ new WebSocket('ws://10.255.255.1/socket'); }} catch (e) {{}}
  document.body.insertAdjacentHTML('beforeend',
    '<img src="http://127.0.0.1:{img}/pixel.png"><img src="http://10.255.255.1/pixel.png">');
  document.getElementById('s').textContent = 'probes-sent';
}});
</script>"""


class Sink:
    """Server TCP yang hanya mencatat koneksi masuk (target WebSocket/gambar yang dilarang)."""

    def __init__(self) -> None:
        self.hits = 0
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = int(self.sock.getsockname()[1])
        self._stop = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _peer = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.hits += 1
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self.sock.close()


class Site:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.pages = dict(PAGES)
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                site.requests.append(("GET", self.path))
                body = site.pages.get(self.path)
                self.send_response(200 if body else 404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body or b"not found")

            def do_POST(self) -> None:
                site.requests.append(("POST", self.path))
                self.send_response(204)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        self.base = f"http://page.test:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(autouse=True)
def _one_chromium_at_a_time(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Satu Chromium sekaligus di seluruh worker xdist (seperti satu browser per proses di
    produksi): beberapa Chromium paralel di mesin kecil (gladi 4 GB) membuat CDP melewati
    tenggat aksi, padahal perilakunya benar."""
    shared = tmp_path_factory.getbasetemp().parent  # sama untuk semua worker satu run
    with (shared / "taos-chromium.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@pytest.fixture
def site() -> Iterator[Site]:
    server = Site()
    yield server
    server.close()


class Started:
    def __init__(self) -> None:
        self.processes: list[BrowserProcess] = []
        self.proxies: list[EgressProxy] = []

    def __call__(self, process: BrowserProcess, proxy: EgressProxy) -> None:
        self.processes.append(process)
        self.proxies.append(proxy)


SLOW_DNS_S = 20.0  # jauh melebihi tenggat resolusi; tanpa tenggat sesi ikut tertahan


def _resolve(host: str) -> Iterable[str]:
    if host.startswith("slow"):
        time.sleep(SLOW_DNS_S)
    if host != "page.test":
        raise OSError("unknown in test")
    return ["127.0.0.1"]


def _policy(site: Site) -> UrlPolicy:
    # Izin test eksplisit: satu titik akhir non-publik (server halaman) dan nama `page.test`.
    guard = AddressGuard(
        _resolve, allowed_endpoints=frozenset({("127.0.0.1", site.port)}), resolve_timeout_s=1.0
    )
    hosts = frozenset({"page.test", "slowdoc.test"})
    return UrlPolicy(HostAllowlist(hosts, frozenset()), guard)


def _run(site: Site, steps: list[dict[str, object]], started: Started, session_s: float = 45.0):
    policy = _policy(site)
    factory = chromium_factory(CHROMIUM, on_start=started)  # flag bawaan saja, tanpa tambahan
    with factory(policy, Limits(30.0, session_s)) as driver:
        return run_steps(parse_steps(steps), driver, policy, text_limit=20_000)


def _assert_cleaned_up(started: Started) -> None:
    assert started.processes, "browser never started"
    for process in started.processes:
        with pytest.raises(ProcessLookupError):
            os.killpg(process.pid, 0)
        assert not process.profile_dir.exists()
        leftover = subprocess.run(  # noqa: S603
            ["/usr/bin/pgrep", "-f", str(process.profile_dir)],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        assert leftover.stdout.strip() == "", f"chromium processes remain: {leftover.stdout}"


def test_reads_javascript_text_follows_by_number_and_blocks_writes(site: Site) -> None:
    started = Started()
    steps: list[dict[str, object]] = [
        {"action": "open", "url": f"{site.base}/index.html"},
        {"action": "scroll", "direction": "down"},
        {"action": "scroll", "direction": "up"},
        {"action": "follow", "n": 1},
    ]

    items = _run(site, steps, started)

    first = items[0]
    assert first.title == "Listing board"
    assert first.text is not None
    assert "rendered-by-javascript" in first.text
    assert "hidden secret text" not in first.text
    assert "Far below the fold" not in first.text  # di luar wilayah terlihat
    assert "[1] link  Next page" in first.text
    assert "blocked.example/x (blocked host)" in first.text
    assert items[3].title == "Second"
    assert items[3].text is not None
    assert "second page body" in items[3].text
    assert not [r for r in site.requests if r[0] != "GET"], site.requests
    assert ("GET", "/next.html") in site.requests
    _assert_cleaned_up(started)


def test_follow_to_blocked_host_is_refused(site: Site) -> None:
    started = Started()

    with pytest.raises(ResearchError, match="blocked host"):
        _run(site, [{"action": "open", "url": f"{site.base}/index.html"},
              {"action": "follow", "n": 2}], started)  # fmt: skip

    _assert_cleaned_up(started)


def test_form_post_on_the_page_never_reaches_the_server(site: Site) -> None:
    started = Started()

    # Halaman yang mencoba mengirim data gagal (read-only), dan request POST tidak keluar.
    with pytest.raises(ResearchError, match="method POST"):
        _run(site, [{"action": "open", "url": f"{site.base}/form.html"}], started)

    assert ("GET", "/form.html") in site.requests
    assert [r for r in site.requests if r[0] == "POST"] == []
    _assert_cleaned_up(started)


def test_page_cannot_navigate_itself_off_the_allowlist(site: Site) -> None:
    started = Started()

    with pytest.raises(ResearchError, match="blocked host"):
        _run(site, [{"action": "open", "url": f"{site.base}/escape.html"}], started)

    _assert_cleaned_up(started)


def test_session_timeout_kills_the_browser(site: Site, tmp_path: Path) -> None:
    del tmp_path
    started = Started()
    many: list[dict[str, object]] = [{"action": "open", "url": f"{site.base}/index.html"}] * 6

    with pytest.raises(ResearchError) as caught:
        _run(site, many, started, session_s=1.5)

    assert caught.value.code == "timeout"
    _assert_cleaned_up(started)


def test_launch_flags_keep_the_proxy_and_proxied_names_working(site: Site) -> None:
    # Review R2 M2: flag berlapis (host-resolver-rules, QUIC mati, satu --disable-features) tidak
    # memutus proxy di 127.0.0.1 maupun nama yang dikirim Chromium ke proxy.
    started = Started()

    items = _run(site, [{"action": "open", "url": f"{site.base}/next.html"}], started)

    argv = started.processes[0].process.args
    assert isinstance(argv, list)
    assert HOST_RESOLVER_RULES in argv
    assert "--disable-quic" in argv
    assert sum(str(a).startswith("--disable-features=") for a in argv) == 1
    assert items[0].title == "Second"
    _assert_cleaned_up(started)


def test_chromium_never_resolves_names_itself(site: Site) -> None:
    # `page.test` gagal di resolver Chromium (host-resolver-rules) dan hanya dikenal penjaga:
    # halaman terbuka = nama tujuan di-resolve proxy, ke alamat yang sudah dicek.
    started = Started()

    items = _run(site, [{"action": "open", "url": f"{site.base}/next.html"}], started)

    assert items[0].title == "Second"
    assert ("page.test", "127.0.0.1", site.port) in started.proxies[0].connected
    _assert_cleaned_up(started)


def test_websocket_and_images_to_private_addresses_never_arrive(site: Site) -> None:
    ws, img = Sink(), Sink()
    site.pages["/probe.html"] = PROBE.format(ws=ws.port, img=img.port).encode()
    started = Started()
    try:
        items = _run(site, [{"action": "open", "url": f"{site.base}/probe.html"},
                            {"action": "scroll", "direction": "down"}], started)  # fmt: skip
        time.sleep(0.5)  # beri waktu koneksi yang (seharusnya tidak) datang
    finally:
        ws.close()
        img.close()

    assert items[0].text is not None
    assert "probes-sent" in items[0].text
    assert ws.hits == 0, "WebSocket reached a loopback port outside the allowance"
    assert img.hits == 0, "image reached a loopback port outside the allowance"
    refused = " ".join(started.proxies[0].refused)
    assert "127.0.0.1" in refused  # WebSocket lewat proxy dan ditolak di sana
    _assert_cleaned_up(started)


SLOW = b"""<!doctype html><title>Slow</title><p>slow page</p>
<img src="http://slow.test/pixel.png"><script src="https://slow2.test/x.js"></script>"""


def test_slow_dns_for_subresources_does_not_stall_the_session(site: Site) -> None:
    # Review R2 M1: lapisan CDP tidak me-resolve; proxy me-resolve dengan tenggat.
    site.pages["/slow.html"] = SLOW
    started = Started()

    start = time.monotonic()
    items = _run(site, [{"action": "open", "url": f"{site.base}/slow.html"}], started)
    elapsed = time.monotonic() - start

    assert items[0].title == "Slow"
    assert elapsed < SLOW_DNS_S / 2
    assert any("did not resolve in time" in r for r in started.proxies[0].refused)
    with browser_slot():  # slot sudah dilepas
        pass
    _assert_cleaned_up(started)


def test_slow_dns_for_the_main_document_is_blocked_within_the_deadline(site: Site) -> None:
    started = Started()

    start = time.monotonic()
    with pytest.raises(ResearchError, match="did not resolve in time"):
        _run(site, [{"action": "open", "url": f"http://slowdoc.test:{site.port}/next.html"}],
             started)  # fmt: skip
    elapsed = time.monotonic() - start

    assert elapsed < SLOW_DNS_S / 2
    with browser_slot():
        pass
    _assert_cleaned_up(started)
