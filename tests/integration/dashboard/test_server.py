"""Dashboard web hanya-baca (#135, B46): HTTP sungguhan ke 127.0.0.1 pada port ephemeral."""

import hashlib
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from taos.dashboard import readonly
from taos.dashboard.server import DashboardApp, make_server
from tests.integration.dashboard.seed import (
    API_KEY,
    TOKEN,
    XSS_NAME,
    make_profile,
    seed_journal,
)


@contextmanager
def serving(profiles: tuple[str, ...], **kwargs: object) -> Iterator[str]:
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
    other = make_profile("other")
    seed_journal(other, strategy_name="mean-revert")
    with serving(("demo", "other")) as url:
        html = httpx.get(url + "/", headers=_auth()).text

    assert "mean-revert" in html
    assert "momentum" in html


def test_token_only_unlocks_its_own_profiles(demo: Path) -> None:
    secret = "another-token-abcdefghijklmnopqrstu"
    other = make_profile("other", token=secret)
    seed_journal(other, strategy_name="mean-revert")
    with serving(("demo", "other")) as url:
        mine = httpx.get(url + "/api/summary.json", headers=_auth()).json()
        theirs = httpx.get(url + "/api/summary.json", headers=_auth(secret)).json()

    assert [p["name"] for p in mine["profiles"]] == ["demo"]
    assert [p["name"] for p in theirs["profiles"]] == ["other"]


def test_locked_database_shows_error_box_not_500(demo: Path) -> None:
    other = make_profile("other")
    seed_journal(other, strategy_name="mean-revert")
    locker = sqlite3.connect(demo / "trades.db", isolation_level=None)
    locker.execute("PRAGMA locking_mode = EXCLUSIVE")
    locker.execute("BEGIN EXCLUSIVE")
    locker.execute("DELETE FROM llm_costs")
    try:
        with serving(("demo", "other"), timeout_s=0.2) as url:
            response = httpx.get(url + "/", headers=_auth(), timeout=10)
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
