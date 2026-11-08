"""R12/R17: plafon byte, transport terpotong, dan redirect ke host terlarang."""

import httpx
import pytest

from taos.research.errors import ResearchError
from taos.research.fetch import Fetcher, check_status

PUBLIC = ["93.184.216.34"]


def _fetcher(handler, resolver=lambda _h: PUBLIC):  # type: ignore[no-untyped-def]
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    return Fetcher(client=client, resolver=resolver)


def test_redirect_to_internal_host_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})

    with pytest.raises(ResearchError) as caught:
        _fetcher(handler).get("https://news.example.com/a", timeout_s=5)
    assert caught.value.code == "invalid_input"


def test_redirect_to_public_host_is_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(200, text="hello")

    response = _fetcher(handler).get("https://news.example.com/old", timeout_s=5)
    assert response.text() == "hello"
    assert response.url.endswith("/new")


def test_name_resolving_to_private_ip_is_refused() -> None:
    fetcher = _fetcher(lambda _r: httpx.Response(200), resolver=lambda _h: ["192.168.1.1"])
    with pytest.raises(ResearchError, match="non-public"):
        fetcher.get("https://sneaky.example.com/", timeout_s=5)


def test_body_over_the_cap_fails_instead_of_truncating() -> None:
    fetcher = _fetcher(lambda _r: httpx.Response(200, content=b"x" * 2000))
    with pytest.raises(ResearchError, match="larger than"):
        fetcher.get("https://news.example.com/", timeout_s=5, max_bytes=1000)


def test_short_body_against_content_length_is_retried_once() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        headers = {"content-length": "100"} if len(calls) == 1 else {}
        return httpx.Response(200, content=b"short", headers=headers)

    response = _fetcher(handler).get("https://news.example.com/", timeout_s=5)
    assert response.body == b"short"
    assert len(calls) == 2


def test_user_agent_is_explicit() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["user-agent"])
        return httpx.Response(200)

    _fetcher(handler).get("https://news.example.com/", timeout_s=5)
    assert seen[0].startswith("taos-research/")


def test_no_time_left_is_a_timeout() -> None:
    with pytest.raises(ResearchError) as caught:
        _fetcher(lambda _r: httpx.Response(200)).get("https://news.example.com/", timeout_s=0)
    assert caught.value.code == "timeout"


@pytest.mark.parametrize(
    ("status", "headers", "code"),
    [
        (404, {}, "not_found"),
        (429, {"retry-after": "30"}, "rate_limited"),
        (403, {"x-ratelimit-remaining": "0"}, "rate_limited"),
        (403, {}, "upstream_error"),  # 403 tanpa bukti kuota bukan pembatasan laju
        (401, {}, "setup_required"),
        (500, {}, "upstream_error"),
    ],
)
def test_status_mapping(status: int, headers: dict[str, str], code: str) -> None:
    from taos.research.fetch import Response  # noqa: PLC0415

    with pytest.raises(ResearchError) as caught:
        check_status(Response("https://x.example/", status, headers, b""))
    assert caught.value.code == code
