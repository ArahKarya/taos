"""B65 §2: keputusan penjaga jaringan untuk tiap `Fetch.requestPaused`."""

import pytest

from taos.research.browser.hosts import AddressGuard, UrlPolicy, parse_allowlist
from taos.research.browser.netguard import MainFrame, Paused, decide, paused_from_event

RESOLVE = {"www.binance.com": ["93.184.216.34"], "cdn.example.net": ["93.184.216.40"]}
MAIN = MainFrame(session_id="S-page", frame_id="F-main")


def _policy() -> UrlPolicy:
    return UrlPolicy(parse_allowlist(["www.binance.com"]), AddressGuard(lambda h: RESOLVE[h]))


def _paused(
    url: str,
    *,
    method: str = "GET",
    resource: str = "Document",
    frame: str = "F-main",
    session: str | None = "S-page",
) -> Paused:
    return Paused("R1", url, method, resource, frame, session)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "post"])
def test_non_get_requests_are_blocked_even_on_allowlisted_hosts(method: str) -> None:
    for resource in ("Document", "XHR", "Fetch", "Other"):
        verdict = decide(_paused("https://www.binance.com/api", method=method,
                                 resource=resource), _policy(), MAIN)  # fmt: skip

        assert not verdict.allow
        assert "method" in verdict.reason


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_get_and_head_on_allowlisted_document_continue(method: str) -> None:
    verdict = decide(_paused("https://www.binance.com/en", method=method), _policy(), MAIN)

    assert verdict.allow


def test_main_frame_document_outside_allowlist_is_blocked() -> None:
    verdict = decide(_paused("https://cdn.example.net/"), _policy(), MAIN)

    assert not verdict.allow
    assert "blocked host" in verdict.reason
    assert verdict.main_document


def test_subresource_from_other_public_host_continues() -> None:
    for resource in ("Script", "Image", "Stylesheet", "XHR", "Fetch", "Font"):
        verdict = decide(_paused("https://cdn.example.net/x", resource=resource), _policy(), MAIN)

        assert verdict.allow


def test_iframe_document_is_a_subresource_but_still_address_checked() -> None:
    other_frame = _paused("https://cdn.example.net/embed", frame="F-child")
    other_session = _paused("https://cdn.example.net/embed", session="S-oopif")

    assert decide(other_frame, _policy(), MAIN).allow
    assert decide(other_session, _policy(), MAIN).allow
    private = _paused("http://169.254.169.254/latest/meta-data/", frame="F-child")
    assert not decide(private, _policy(), MAIN).allow


@pytest.mark.parametrize(
    "url",
    ["http://169.254.169.254/latest/meta-data/", "http://100.64.0.1/", "http://[::1]:9222/json",
     "http://[fd00::1]/", "http://192.168.1.1/admin", "http://127.0.0.1:8080/"],
)  # fmt: skip
def test_private_subresources_are_always_blocked(url: str) -> None:
    verdict = decide(_paused(url, resource="XHR"), _policy(), MAIN)

    assert not verdict.allow


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://cdn.example.net/x", "ws://x.y/"])
def test_other_schemes_are_blocked(url: str) -> None:
    assert not decide(_paused(url, resource="Script"), _policy(), MAIN).allow


def test_data_url_is_fine_as_subresource_but_not_as_main_document() -> None:
    assert decide(_paused("data:image/png;base64,AA", resource="Image"), _policy(), MAIN).allow
    assert not decide(_paused("data:text/html,<form>"), _policy(), MAIN).allow


def test_unknown_main_frame_treats_every_document_as_main() -> None:
    # Sebelum frame utama diketahui, gagal tertutup: dokumen apa pun wajib di allowlist.
    verdict = decide(_paused("https://cdn.example.net/", frame="F-x"), _policy(), None)

    assert not verdict.allow


def test_paused_from_event_reads_cdp_fields() -> None:
    event = {
        "method": "Fetch.requestPaused",
        "sessionId": "S-page",
        "params": {
            "requestId": "interception-1",
            "request": {"url": "https://www.binance.com/", "method": "GET"},
            "frameId": "F-main",
            "resourceType": "Document",
        },
    }

    assert paused_from_event(event) == Paused(
        "interception-1", "https://www.binance.com/", "GET", "Document", "F-main", "S-page"
    )


def test_malformed_event_is_none() -> None:
    assert paused_from_event({"method": "Fetch.requestPaused", "params": {"request": 5}}) is None
