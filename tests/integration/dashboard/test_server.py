"""Dashboard web hanya-baca (#135, B46): HTTP sungguhan ke 127.0.0.1 pada port ephemeral."""

import hashlib
import socket
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from taos.dashboard import readonly
from taos.dashboard.server import DashboardApp, make_server
from taos.dashboard.static import WebApp
from taos.obs import logging as obs_logging
from tests.integration.dashboard.seed import (
    API_KEY,
    FIXED_NOW,
    TOKEN,
    XSS_NAME,
    make_profile,
    seed_journal,
)

OTHER_TOKEN = "other-token-abcdefghijklmnopqrstu"


@contextmanager
def serving(profiles: tuple[str, ...], **kwargs: object) -> Iterator[str]:
    kwargs.setdefault("clock", lambda: FIXED_NOW)
    # Tanpa build SPA kecuali test memberinya: `/` tetap halaman lama walau paket berisi build.
    kwargs.setdefault("webapp", WebApp(None, {}))
    app = DashboardApp.create(profiles, **kwargs)  # pyright: ignore[reportArgumentType]
    server = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def demo() -> Path:
    paths = make_profile("demo")
    seed_journal(paths)
    return paths.root


# --- auth --------------------------------------------------------------------------------------


def test_no_token_is_401(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/")
        api = httpx.get(url + "/api/summary.json")

    assert response.status_code == 401
    assert api.status_code == 401
    assert "BTC/USDT" not in response.text
    assert response.headers["www-authenticate"].startswith("Bearer")


def test_wrong_token_is_401(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/", headers=_auth("dash-token-0123456789-WRONGWRONGW"))
        query = httpx.get(url + "/?token=nope")

    assert response.status_code == 401
    assert query.status_code == 401
    assert "set-cookie" not in query.headers


def test_bearer_token_is_200(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/", headers=_auth())

    assert response.status_code == 200
    assert "BTC/USDT" in response.text
    assert response.headers["content-type"].startswith("text/html")


def test_query_token_sets_strict_httponly_cookie_and_redirects(demo: Path) -> None:
    with serving(("demo",)) as url, httpx.Client(base_url=url) as client:
        first = client.get("/?token=" + TOKEN)
        cookie = first.headers["set-cookie"]
        again = client.get("/")  # tanpa token: cookie sesi saja

    assert first.status_code == 303
    assert first.headers["location"] == "/"
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    assert TOKEN not in cookie  # cookie berisi id sesi acak, bukan token
    assert again.status_code == 200
    assert "BTC/USDT" in again.text


def test_forged_cookie_is_401(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/", cookies={"taos_dash": TOKEN})

    assert response.status_code == 401


def test_repeated_failures_are_rate_limited(demo: Path) -> None:
    with serving(("demo",), max_failures=3) as url:
        codes = [httpx.get(url + "/", headers=_auth("x" * 30)).status_code for _ in range(4)]
        blocked = httpx.get(url + "/", headers=_auth())

    assert codes == [401, 401, 401, 429]
    assert blocked.status_code == 429  # token benar pun ditahan selama jendela berlaku


def test_token_never_logged(demo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with serving(("demo",)) as url:
        httpx.get(url + "/?token=" + TOKEN)

    captured = capsys.readouterr()
    assert TOKEN not in captured.err + captured.out


# --- metode dan hanya-baca ----------------------------------------------------------------------


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_non_get_methods_are_405(demo: Path, method: str) -> None:
    with serving(("demo",)) as url:
        response = httpx.request(method, url + "/", headers=_auth(), content=b"x=1")

    assert response.status_code == 405
    assert response.headers["allow"] == "GET, HEAD"


def test_head_is_allowed(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.head(url + "/", headers=_auth())

    assert response.status_code == 200
    assert response.content == b""


def test_unknown_path_is_404(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/kill", headers=_auth())

    assert response.status_code == 404


def _digest(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def test_requests_never_write_the_journal(demo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trades, state = demo / "trades.db", demo / "state.db"
    before = (_digest(trades), _digest(state))
    opened: list[str] = []
    real_connect = sqlite3.connect

    def spy(database: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        opened.append(str(database))
        return real_connect(database, *args, **kwargs)  # pyright: ignore[reportArgumentType, reportCallIssue]

    monkeypatch.setattr(sqlite3, "connect", spy)
    with serving(("demo",)) as url:
        for method in ("GET", "POST", "PUT", "DELETE"):
            for path in ("/", "/api/summary.json"):
                httpx.request(method, url + path, headers=_auth())

    assert opened, "dashboard must read the journal"
    assert all(o.startswith("file:") and o.endswith("?mode=ro") for o in opened)
    assert (_digest(trades), _digest(state)) == before


def test_readonly_connection_rejects_writes(demo: Path) -> None:
    conn = readonly.open_readonly(demo / "trades.db", timeout_s=0.2)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM positions")
    finally:
        conn.close()


# --- isi ----------------------------------------------------------------------------------------


def test_page_shows_profile_state(demo: Path) -> None:
    with serving(("demo",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text

    for expected in (
        "demo",
        "paper",  # mode dan venue
        "1045.50",  # ekuitas terakhir, dari Decimal
        "+45.50",  # PnL hari ini
        "4.95",  # drawdown dari puncak 1100
        "short",
        "2600.25",  # harga likuidasi
        "protective_stop",
        "R9",
        "exposure 41% &gt; 40%",
        "mismatch",
        "0.1234",  # biaya LLM hari ini
        "Kill switch ON",  # notice terbaru
    ):
        assert expected in html, expected
    assert 'http-equiv="refresh"' in html


def test_json_summary_has_same_data(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/api/summary.json", headers=_auth())

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    profile = response.json()["profiles"][0]
    assert profile["name"] == "demo"
    assert profile["equity"] == "1045.50"
    assert profile["kill"]["venues"] == {"hl": "kill"}
    short = next(p for p in profile["positions"] if p["side"] == "short")
    assert short["leverage"] == "3"
    assert short["liquidation_price"] == "2600.25"
    assert short["margin"] == "333.33"
    assert profile["orders"][0]["role"] == "protective_stop"
    assert profile["llm_cost_today"] == "0.1234"


def test_malicious_text_is_escaped(demo: Path) -> None:
    paths = make_profile("evil")
    seed_journal(paths, strategy_name=XSS_NAME)
    with serving(("evil",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text

    assert "<script>" not in html
    assert "<img" not in html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=alert(1)&gt; &amp; &quot;quoted&quot;" in html


def test_secrets_are_never_rendered(demo: Path) -> None:
    with serving(("demo",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text
        api = httpx.get(url + "/api/summary.json", headers=_auth()).text

    for body in (html, api):
        assert API_KEY not in body
        assert TOKEN not in body


def test_security_headers(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/", headers=_auth())

    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


# --- banyak profil dan ketahanan --------------------------------------------------------------


def test_multiple_profiles_in_one_page(demo: Path) -> None:
    other = make_profile("other", token=OTHER_TOKEN)
    seed_journal(other, strategy_name="mean-revert")
    with serving(("demo", "other")) as url, httpx.Client(base_url=url) as client:
        client.get("/?token=" + TOKEN)
        client.get("/?token=" + OTHER_TOKEN)  # sesi yang sama mengumpulkan profil kedua
        html = client.get("/").text

    assert "mean-revert" in html
    assert "momentum" in html


def test_token_only_unlocks_its_own_profiles(demo: Path) -> None:
    secret = OTHER_TOKEN
    other = make_profile("other", token=secret)
    seed_journal(other, strategy_name="mean-revert")
    with serving(("demo", "other")) as url:
        mine = httpx.get(url + "/api/summary.json", headers=_auth()).json()
        theirs = httpx.get(url + "/api/summary.json", headers=_auth(secret)).json()

    assert [p["name"] for p in mine["profiles"]] == ["demo"]
    assert [p["name"] for p in theirs["profiles"]] == ["other"]


def test_locked_database_shows_error_box_not_500(demo: Path) -> None:
    other = make_profile("other", token=OTHER_TOKEN)
    seed_journal(other, strategy_name="mean-revert")
    locker = sqlite3.connect(demo / "trades.db", isolation_level=None)
    locker.execute("PRAGMA locking_mode = EXCLUSIVE")
    locker.execute("BEGIN EXCLUSIVE")
    locker.execute("DELETE FROM llm_costs")
    try:
        with serving(("demo", "other"), timeout_s=0.2) as url, httpx.Client(base_url=url) as c:
            c.get("/?token=" + TOKEN)
            c.get("/?token=" + OTHER_TOKEN)
            response = c.get("/", timeout=10)
    finally:
        locker.execute("ROLLBACK")
        locker.close()

    assert response.status_code == 200
    assert 'class="error"' in response.text
    assert "locked" in response.text
    assert "mean-revert" in response.text  # profil lain tetap tampil


def test_unmigrated_database_shows_error_box(demo: Path) -> None:
    (demo / "trades.db").unlink()
    sqlite3.connect(demo / "trades.db").close()  # DB kosong: migrasi belum jalan
    with serving(("demo",)) as url:
        response = httpx.get(url + "/", headers=_auth())

    assert response.status_code == 200
    assert "migrat" in response.text


def test_error_box_hides_absolute_paths(demo: Path) -> None:
    (demo / "config.yaml").write_text("mode: [broken\n", encoding="utf-8")
    with serving(("demo",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text

    assert 'class="error"' in html
    assert "ConfigError" in html
    assert str(demo.parent) not in html


# --- sesi (L6) ---------------------------------------------------------------------------------


def test_stale_cookie_is_not_a_failure_and_is_cleared(demo: Path) -> None:
    with serving(("demo",), max_failures=2) as url:
        responses = [httpx.get(url + "/", cookies={"taos_dash": "expired"}) for _ in range(3)]
        after = httpx.get(url + "/", headers=_auth())

    assert [r.status_code for r in responses] == [401, 401, 401]
    assert "session expired" in responses[0].text
    assert "?token=" in responses[0].text
    assert "Max-Age=0" in responses[0].headers["set-cookie"]
    assert after.status_code == 200  # cookie basi tidak memicu pembatas


# --- Host allowlist dan Sec-Fetch-Site (M2) ----------------------------------------------------


def test_rebinding_host_is_rejected(demo: Path) -> None:
    with serving(("demo",)) as url:
        evil = httpx.get(url + "/", headers={**_auth(), "Host": "evil.example:8787"})
        no_port = httpx.get(url + "/", headers={**_auth(), "Host": "attacker.test"})

    assert evil.status_code == 421
    assert no_port.status_code == 421
    assert "BTC/USDT" not in evil.text


def test_loopback_hosts_are_accepted(demo: Path) -> None:
    with serving(("demo",)) as url:
        codes = [
            httpx.get(url + "/", headers={**_auth(), "Host": host}).status_code
            for host in ("127.0.0.1:8787", "localhost:8787", "[::1]:8787", "127.0.0.1")
        ]

    assert codes == [200, 200, 200, 200]


def test_configured_magicdns_name_is_accepted(demo: Path) -> None:
    with serving(("demo",), allowed_hosts=("pi.tailnet-abc.ts.net",)) as url:
        ok = httpx.get(url + "/", headers={**_auth(), "Host": "pi.tailnet-abc.ts.net:8787"})
        other = httpx.get(url + "/", headers={**_auth(), "Host": "pi.evil.ts.net:8787"})

    assert ok.status_code == 200
    assert other.status_code == 421


def test_cross_site_fetch_is_rejected(demo: Path) -> None:
    with serving(("demo",)) as url:
        cross = httpx.get(url + "/", headers={**_auth(), "Sec-Fetch-Site": "cross-site"})
        same = httpx.get(url + "/", headers={**_auth(), "Sec-Fetch-Site": "same-origin"})
        typed = httpx.get(url + "/", headers={**_auth(), "Sec-Fetch-Site": "none"})

    assert cross.status_code == 403
    assert (same.status_code, typed.status_code) == (200, 200)


# --- slowloris (M1) ---------------------------------------------------------------------------


def _port(url: str) -> int:
    return int(url.rsplit(":", 1)[1])


def _closed_within(sock: socket.socket, seconds: float) -> bool:
    sock.settimeout(seconds)
    try:
        return sock.recv(1024) == b""
    except TimeoutError:
        return False
    except ConnectionResetError:
        return True


def _busy_within(sock: socket.socket, seconds: float) -> bool:
    """Kelebihan batas dijawab cepat `503 Retry-After: 1` (B58), bukan ditutup tanpa jawaban."""
    sock.settimeout(seconds)
    try:
        reply = sock.recv(1024)
    except (TimeoutError, ConnectionResetError):
        return False
    return reply.startswith(b"HTTP/1.1 503") and b"Retry-After: 1" in reply


def test_partial_request_is_closed_and_does_not_block(demo: Path) -> None:
    with serving(("demo",), request_timeout_s=0.5) as url:
        slow = socket.create_connection(("127.0.0.1", _port(url)))
        slow.sendall(b"GET / HT")  # baris permintaan tidak pernah selesai
        started = time.monotonic()
        normal = httpx.get(url + "/", headers=_auth(), timeout=5)
        normal_s = time.monotonic() - started
        closed = _closed_within(slow, 3)
        slow.close()

    assert normal.status_code == 200
    assert normal_s < 0.5  # tidak menunggu koneksi lambat
    assert closed


def test_connection_cap_drops_excess_quickly(demo: Path) -> None:
    with serving(("demo",), request_timeout_s=1.0, max_connections=2) as url:
        hogs = [socket.create_connection(("127.0.0.1", _port(url))) for _ in range(2)]
        for hog in hogs:
            hog.sendall(b"GET / HT")
        time.sleep(0.2)
        extra = socket.create_connection(("127.0.0.1", _port(url)))
        extra.sendall(b"GET / HTTP/1.0\r\n\r\n")
        dropped = _busy_within(extra, 0.5)
        extra.close()
        hogs_closed = [_closed_within(hog, 3) for hog in hogs]
        for hog in hogs:
            hog.close()
        recovered = httpx.get(url + "/", headers=_auth(), timeout=5)

    assert dropped
    assert hogs_closed == [True, True]
    assert recovered.status_code == 200


def test_oversized_request_line_is_rejected(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/?" + "a" * 9000, headers=_auth())

    assert response.status_code == 414


def test_oversized_headers_are_rejected(demo: Path) -> None:
    with serving(("demo",)) as url:
        response = httpx.get(url + "/", headers={**_auth(), "X-Pad": "b" * 20000})

    assert response.status_code == 431


# --- token dari berkas khusus (M3) -------------------------------------------------------------


def test_dashboard_does_not_load_env_secrets(demo: Path) -> None:
    (demo / ".env").chmod(0o644)  # load_secrets akan menolak ini; dashboard tidak membacanya
    with serving(("demo",)) as url:
        response = httpx.get(url + "/", headers=_auth())

    assert response.status_code == 200
    assert obs_logging.registered_secret_count() == 1  # hanya token dashboard, bukan kunci API


def test_trickling_client_hits_the_total_deadline(demo: Path) -> None:
    """Review M1: timeout per-recv saja bisa diakali satu baris header tiap beberapa detik."""
    with serving(("demo",), request_timeout_s=1.0, request_deadline_s=1.5) as url:
        sock = socket.create_connection(("127.0.0.1", _port(url)), timeout=5)
        started = time.monotonic()
        try:
            sock.sendall(b"GET / HTTP/1.1\r\n")
            while time.monotonic() - started < 6:
                time.sleep(0.4)
                sock.sendall(b"X-Slow: 1\r\n")
        except OSError:
            pass
        elapsed = time.monotonic() - started
        sock.close()

    assert elapsed < 4


def test_per_ip_cap_leaves_room_for_other_clients(demo: Path) -> None:
    with serving(("demo",), request_timeout_s=2.0, max_connections=16, max_per_ip=2) as url:
        hogs = [socket.create_connection(("127.0.0.1", _port(url))) for _ in range(2)]
        for hog in hogs:
            hog.sendall(b"GET / HT")
        time.sleep(0.2)
        extra = socket.create_connection(("127.0.0.1", _port(url)))
        extra.sendall(b"GET / HTTP/1.0\r\n\r\n")
        dropped = _busy_within(extra, 0.5)
        extra.close()
        for hog in hogs:
            hog.close()
        time.sleep(0.2)
        recovered = httpx.get(url + "/", headers=_auth(), timeout=5)

    assert dropped
    assert recovered.status_code == 200
