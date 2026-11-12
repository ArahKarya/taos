"""U3 (B60): klien LocalAPI tailscaled `whois` terhadap LocalAPI palsu di socket unix."""

import json
import os
import threading
import time
from pathlib import Path

import pytest

from taos.tailnet.whois import (
    MAX_BODY,
    WRITE_TTL_S,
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
        found = socket_lookup(api.path, owner_uid=os.getuid())("100.101.102.103", 51234)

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
        socket_lookup(api.path, owner_uid=os.getuid())("fd7a:115c:a1e0::1", 443)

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


def _ident(login: str = "a@b") -> TailnetIdentity:
    return TailnetIdentity(login, None, None, None, ())


def test_write_decisions_use_a_ten_second_ttl() -> None:
    now = [0.0]
    calls: list[str] = []

    def lookup(peer: str, _port: int) -> TailnetIdentity:
        calls.append(peer)
        return _ident()

    cache = WhoisCache(lookup, clock=lambda: now[0])
    cache.resolve("p", 1)
    now[0] += 11  # > 10 s: bacaan masih memakai cache 30 s, keputusan tulis tidak
    cache.resolve("p", 1)
    assert calls == ["p"]
    cache.resolve("p", 1, write=True)
    assert calls == ["p", "p"]
    now[0] += 9
    cache.resolve("p", 1, write=True)
    assert calls == ["p", "p"]
    assert WRITE_TTL_S <= 10.0


def test_lookup_does_not_hold_a_global_lock_and_dedupes_per_peer() -> None:
    release = threading.Event()
    calls: list[str] = []

    def lookup(peer: str, _port: int) -> TailnetIdentity:
        calls.append(peer)
        if peer == "slow":
            assert release.wait(5)
        return _ident(peer)

    cache = WhoisCache(lookup)
    results: list[str] = []
    slow = [threading.Thread(target=lambda: results.append(cache.resolve("slow", 1).login))
            for _ in range(3)]  # fmt: skip
    for thread in slow:
        thread.start()
    deadline = time.monotonic() + 5
    while "slow" not in calls and time.monotonic() < deadline:
        time.sleep(0.01)
    fast = threading.Thread(target=lambda: results.append(cache.resolve("fast", 1).login))
    fast.start()
    fast.join(2)
    assert not fast.is_alive()  # IP lain tidak tertahan lookup yang lambat
    assert results == ["fast"]
    release.set()
    for thread in slow:
        thread.join(5)
    assert results == ["fast", "slow", "slow", "slow"]
    assert calls.count("slow") == 1  # satu lookup untuk tiga permintaan serentak


def test_socket_must_be_owned_by_root() -> None:
    with fake_localapi() as api:
        api.set("100.64.0.8", whois_body())
        with pytest.raises(WhoisError, match="not owned by root"):
            socket_lookup(api.path)("100.64.0.8", 1)  # milik user test, bukan uid 0
        assert api.requests == []  # tidak ada permintaan ke socket yang tidak dipercaya


def test_symlinked_socket_is_refused(tmp_path: Path) -> None:
    with fake_localapi() as api:
        api.set("100.64.0.8", whois_body())
        link = tmp_path / "ts.sock"
        link.symlink_to(api.path)
        with pytest.raises(WhoisError, match="symlink"):
            socket_lookup(link, owner_uid=os.getuid())("100.64.0.8", 1)
        assert api.requests == []


def test_regular_file_is_not_a_socket(tmp_path: Path) -> None:
    fake = tmp_path / "ts.sock"
    fake.write_text("")
    with pytest.raises(WhoisError, match="not a socket"):
        socket_lookup(fake, owner_uid=os.getuid())("100.64.0.8", 1)


def _burst(cache: WhoisCache, n: int) -> list[str]:
    out: list[str] = []
    lock = threading.Lock()

    def one() -> None:
        try:
            got = cache.resolve("p", 1, write=True).login
        except WhoisError as exc:
            got = f"error:{exc}"
        except RuntimeError as exc:
            got = f"crash:{exc}"
        with lock:
            out.append(got)

    threads = [threading.Thread(target=one) for _ in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not any(t.is_alive() for t in threads)  # tidak ada penunggu yang menggantung
    return out


def test_burst_shares_one_slow_lookup_and_its_failure() -> None:
    """Leader lambat lalu gagal: semua penunggu menerima kegagalan yang sama (fail closed), bukan
    None/hasil basi, dan hanya satu lookup yang menyentuh tailscaled."""
    calls: list[str] = []

    def lookup(peer: str, _port: int) -> TailnetIdentity:
        calls.append(peer)
        time.sleep(0.3)
        raise WhoisError("tailscaled is not answering (TimeoutError)")

    cache = WhoisCache(lookup)
    out = _burst(cache, 32)
    assert out == ["error:tailscaled is not answering (TimeoutError)"] * 32
    assert calls == ["p"]
    assert cache._inflight == {}  # pyright: ignore[reportPrivateUsage]


def test_burst_after_success_all_get_the_identity() -> None:
    calls: list[str] = []

    def lookup(peer: str, _port: int) -> TailnetIdentity:
        calls.append(peer)
        time.sleep(0.2)
        return _ident()

    out = _burst(WhoisCache(lookup), 32)
    assert out == ["a@b"] * 32
    assert calls == ["p"]


def test_unexpected_lookup_crash_does_not_strand_waiters() -> None:
    """Bug di lookup (bukan WhoisError) tidak meninggalkan entri in-flight: tiap penunggu menjadi
    leader sendiri dan melihat crash itu; tidak ada yang tertahan atau mendapat identitas."""

    def lookup(_peer: str, _port: int) -> TailnetIdentity:
        time.sleep(0.05)
        raise RuntimeError("bug")

    cache = WhoisCache(lookup)
    out = _burst(cache, 8)
    assert out == ["crash:bug"] * 8
    assert cache._inflight == {}  # pyright: ignore[reportPrivateUsage]
