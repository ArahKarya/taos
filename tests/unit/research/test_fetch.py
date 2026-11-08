"""R12/R17: plafon byte, transport terpotong, dan redirect ke host terlarang."""

import httpx
import pytest

from taos.research.errors import ResearchError
from taos.research.fetch import Fetcher, check_status
from tests.research_transport import PINNED, transport

PUBLIC = ["93.184.216.34"]


def _fetcher(handler, resolver=lambda _h: PUBLIC):  # type: ignore[no-untyped-def]
    client = httpx.Client(transport=transport(handler), follow_redirects=False)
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


def test_connection_is_pinned_to_the_validated_address() -> None:
    # DNS rebinding (review #52): httpx tidak boleh me-resolve ulang setelah kita memeriksa.
    PINNED.clear()
    _fetcher(lambda _r: httpx.Response(200, text="ok")).get(
        "https://news.example.com/a", timeout_s=5
    )

    assert PINNED == [("93.184.216.34", "news.example.com", "news.example.com")]


def test_gzip_bomb_is_capped_on_decompressed_size() -> None:
    import gzip  # noqa: PLC0415

    bomb = gzip.compress(b"\0" * 5_000_000)

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=bomb, headers={"content-encoding": "gzip"})

    with pytest.raises(ResearchError, match="larger than"):
        _fetcher(handler).get("https://news.example.com/", timeout_s=5, max_bytes=100_000)


def test_gzip_body_within_cap_is_decoded() -> None:
    import gzip  # noqa: PLC0415

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=gzip.compress(b"hello"), headers={"content-encoding": "gzip"}
        )

    assert _fetcher(handler).get("https://news.example.com/", timeout_s=5).body == b"hello"


def test_secret_headers_are_dropped_on_cross_host_redirect() -> None:
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("authorization")))
        if request.url.host == "api.github.com":
            return httpx.Response(302, headers={"location": "https://cdn.example.net/x"})
        return httpx.Response(200)

    _fetcher(handler).get(
        "https://api.github.com/repos/a/b", timeout_s=5, headers={"Authorization": "Bearer t"}
    )

    assert seen == [("api.github.com", "Bearer t"), ("cdn.example.net", None)]


def test_total_deadline_covers_slow_bodies() -> None:
    class Clock:
        now = 0.0

        def __call__(self) -> float:
            self.now += 0.6  # setiap pemeriksaan "menghabiskan" 0.6 detik
            return self.now

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 10)

    client = httpx.Client(transport=transport(handler), follow_redirects=False)
    fetcher = Fetcher(client=client, resolver=lambda _h: PUBLIC, clock=Clock())
    with pytest.raises(ResearchError) as caught:
        fetcher.get("https://news.example.com/", timeout_s=1)
    assert caught.value.code == "timeout"
