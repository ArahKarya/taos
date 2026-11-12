"""U3 (B60): klien LocalAPI tailscaled `whois` terhadap LocalAPI palsu di socket unix."""

import json
from pathlib import Path

import pytest

from taos.tailnet.whois import (
    MAX_BODY,
    TailnetIdentity,
    WhoisCache,
    WhoisError,
    fetch_whois,
    parse_whois,
    socket_lookup,
)
from tests.fake_localapi import fake_localapi, whois_body


def test_whois_request_format_and_parsing() -> None:
    with fake_localapi() as api:
        api.set("100.101.102.103", whois_body())
        found = socket_lookup(api.path)("100.101.102.103", 51234)

    assert found == TailnetIdentity(
        login="alice@example.com", display_name="Alice", node="alice-phone",
        node_id="nX1yZ2CNTRL", tags=(),
    )  # fmt: skip
    assert api.requests == [
        {"path": "/localapi/v0/whois", "addr": "100.101.102.103:51234",
         "host": "local-tailscaled.sock"},
    ]  # fmt: skip


def test_ipv6_peer_is_bracketed() -> None:
    with fake_localapi() as api:
        api.set("fd7a:115c:a1e0::1", whois_body())
        socket_lookup(api.path)("fd7a:115c:a1e0::1", 443)

    assert api.requests[0]["addr"] == "[fd7a:115c:a1e0::1]:443"


def test_tagged_node_keeps_tags_and_tagged_login() -> None:
    found = parse_whois(json.dumps(whois_body(tags=("tag:server",))).encode())

    assert found.tags == ("tag:server",)
    assert found.login == "tagged-devices"


def test_node_name_falls_back_to_magicdns_label() -> None:
    body = whois_body()
    node = body["Node"]
    assert isinstance(node, dict)
    del node["ComputedName"]  # pyright: ignore[reportUnknownMemberType]

    assert parse_whois(json.dumps(body).encode()).node == "alice-phone"


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[]", json.dumps({"Node": {}}).encode(),
     json.dumps({"UserProfile": {"LoginName": ""}}).encode()],
)  # fmt: skip
def test_bad_answers_fail_closed(body: bytes) -> None:
    with pytest.raises(WhoisError):
        parse_whois(body)


def test_unknown_peer_and_http_errors_fail_closed() -> None:
    with fake_localapi() as api:
        api.set("100.64.0.9", {"error": "boom"}, status=500)
        with pytest.raises(WhoisError, match="HTTP 404"):
            fetch_whois(api.path, "100.64.0.8", 1)
        with pytest.raises(WhoisError, match="HTTP 500"):
            fetch_whois(api.path, "100.64.0.9", 1)


def test_oversized_answer_fails_closed() -> None:
    with fake_localapi() as api:
        api.set("100.64.0.8", b"x" * (MAX_BODY + 10))
        with pytest.raises(WhoisError, match="too large"):
            fetch_whois(api.path, "100.64.0.8", 1)


def test_missing_socket_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(WhoisError, match="not answering"):
        fetch_whois(tmp_path / "nope.sock", "100.64.0.8", 1)


def test_cache_hits_and_failure_expiry() -> None:
    now = [0.0]
    calls: list[str] = []

    def lookup(peer: str, _port: int) -> TailnetIdentity:
        calls.append(peer)
        if peer == "bad":
            raise WhoisError("nope")
        return TailnetIdentity("a@b", None, None, None, ())

    cache = WhoisCache(lookup, clock=lambda: now[0])
    cache.resolve("good", 1)
    cache.resolve("good", 2)
    for _ in range(2):
        with pytest.raises(WhoisError):
            cache.resolve("bad", 1)
    assert calls == ["good", "bad"]
    now[0] += 6  # kegagalan kedaluwarsa setelah 5 s, sukses masih berlaku (30 s)
    cache.resolve("good", 1)
    with pytest.raises(WhoisError):
        cache.resolve("bad", 1)
    assert calls == ["good", "bad", "bad"]
    now[0] += 30
    cache.resolve("good", 1)
    assert calls == ["good", "bad", "bad", "good"]
