"""`POST /api/v1/login|logout` (U1): same-origin, batas body, lockout, cookie sesi."""

import socket
from collections.abc import Iterator
from urllib.parse import urlsplit

import httpx
import pytest

from taos.obs import logging as obs_logging
from tests.integration.dashboard.seed import TOKEN, make_profile
from tests.integration.dashboard.test_server import OTHER_TOKEN, serving

WRONG = "dash-token-0123456789-WRONGWRONGW"


@pytest.fixture
def url() -> Iterator[str]:
    make_profile("demo")
    make_profile("other", token=OTHER_TOKEN)
    with serving(("demo", "other"), max_failures=3) as base:
        yield base


def _origin(url: str) -> dict[str, str]:
    return {"Origin": url, "Sec-Fetch-Site": "same-origin"}


def _login(client: httpx.Client, url: str, token: str, **headers: str) -> httpx.Response:
    return client.post(
        f"{url}/api/v1/login", json={"token": token}, headers={**_origin(url), **headers}
    )


def test_login_sets_session_cookie_and_opens_the_api(url: str) -> None:
    with httpx.Client() as client:
        response = _login(client, url, TOKEN)
        session = client.get(f"{url}/api/v1/session")

    assert response.status_code == 200
    assert response.json()["data"] == {"profiles": ["demo"]}
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    assert "Secure" not in cookie  # HTTP polos (tanpa TLS)
    assert TOKEN not in cookie
    assert session.json()["data"]["profiles"] == ["demo"]


def test_second_login_merges_profiles(url: str) -> None:
    with httpx.Client() as client:
        _login(client, url, TOKEN)
        merged = _login(client, url, OTHER_TOKEN)

    assert merged.json()["data"]["profiles"] == ["demo", "other"]


def test_logout_invalidates_the_session_server_side(url: str) -> None:
    with httpx.Client() as client:
        _login(client, url, TOKEN)
        stolen = client.cookies.get("taos_dash")
        out = client.post(f"{url}/api/v1/logout", json={}, headers=_origin(url))
        after = httpx.get(f"{url}/api/v1/session", cookies={"taos_dash": stolen or ""})

    assert out.status_code == 200
    assert out.json()["data"] == {"logged_out": True}
    assert "Max-Age=0" in out.headers["set-cookie"]
    assert after.status_code == 401


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
    ],
)
def test_cross_origin_login_is_refused(url: str, headers: dict[str, str]) -> None:
    response = httpx.post(f"{url}/api/v1/login", json={"token": TOKEN}, headers=headers)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert "set-cookie" not in response.headers


def test_cross_origin_logout_is_refused(url: str) -> None:
    response = httpx.post(f"{url}/api/v1/logout", headers={"Origin": "http://evil.example"})

    assert response.status_code == 403


def test_wrong_tokens_count_toward_lockout(url: str) -> None:
    with httpx.Client() as client:
        codes = [_login(client, url, WRONG).status_code for _ in range(3)]
        locked = _login(client, url, TOKEN)
        api = client.get(f"{url}/api/v1/session", headers={"Authorization": f"Bearer {TOKEN}"})

    assert codes == [401, 401, 401]
    assert locked.status_code == 429
    assert locked.headers["retry-after"] == "300"
    assert api.status_code == 429
    assert api.json()["error"]["code"] == "rate_limited"


def test_body_limits_and_validation(url: str) -> None:
    big = httpx.post(
        f"{url}/api/v1/login",
        content=b"x" * 5000,
        headers={**_origin(url), "Content-Type": "application/json"},
    )
    form = httpx.post(f"{url}/api/v1/login", data={"token": TOKEN}, headers=_origin(url))
    not_json = httpx.post(
        f"{url}/api/v1/login",
        content=b"{nope",
        headers={**_origin(url), "Content-Type": "application/json"},
    )
    no_token = httpx.post(f"{url}/api/v1/login", json={"tok": 1}, headers=_origin(url))

    assert big.status_code == 413
    assert form.status_code == 415
    assert not_json.status_code == 400
    assert no_token.status_code == 400


def test_chunked_body_is_refused(url: str) -> None:
    def chunks() -> Iterator[bytes]:
        yield b'{"token": "'
        yield TOKEN.encode() + b'"}'

    response = httpx.post(
        f"{url}/api/v1/login",
        content=chunks(),
        headers={**_origin(url), "Content-Type": "application/json"},
    )

    assert response.status_code == 400


def test_get_on_login_is_405(url: str) -> None:
    response = httpx.get(f"{url}/api/v1/login", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code in {404, 405}


def test_truncated_body_does_not_hang_or_authenticate(url: str) -> None:
    parts = urlsplit(url)
    host = f"127.0.0.1:{parts.port}"
    with socket.create_connection((parts.hostname or "", parts.port or 0), timeout=15) as sock:
        sock.sendall(
            f"POST /api/v1/login HTTP/1.1\r\nHost: {host}\r\nOrigin: http://{host}\r\n"
            "Content-Type: application/json\r\nContent-Length: 100\r\n\r\n".encode()
            + b'{"token": "x'
        )
        sock.shutdown(socket.SHUT_WR)
        reply = sock.recv(4096)

    assert b" 400 " in reply.split(b"\r\n", 1)[0]


def test_token_never_logged(url: str, capfd: pytest.CaptureFixture[str]) -> None:
    obs_logging.register_secret(TOKEN)
    with httpx.Client() as client:
        _login(client, url, TOKEN)
        client.get(f"{url}/api/v1/session?token={TOKEN}")

    captured = capfd.readouterr()
    assert TOKEN not in captured.err + captured.out


@pytest.mark.parametrize(
    "headers",
    [
        {},  # tanpa Origin dan tanpa Bearer
        {"Sec-Fetch-Site": "same-origin"},
        {"Origin": "http://127.0.0.1"},  # tanpa port: origin lain
    ],
)
def test_login_requires_exact_own_origin(url: str, headers: dict[str, str]) -> None:
    response = httpx.post(f"{url}/api/v1/login", json={"token": TOKEN}, headers=headers)

    assert response.status_code == 403
    assert "set-cookie" not in response.headers


def test_bearer_script_may_post_without_origin(url: str) -> None:
    auth = {"Authorization": f"Bearer {TOKEN}"}
    response = httpx.post(f"{url}/api/v1/logout", json={}, headers=auth)

    assert response.status_code == 200


def test_logout_requires_json_content_type(url: str) -> None:
    response = httpx.post(f"{url}/api/v1/logout", headers=_origin(url))

    assert response.status_code == 415
