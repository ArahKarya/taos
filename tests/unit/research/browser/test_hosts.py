"""B65 §0.2: allowlist host dokumen dan penjaga alamat setelah resolusi DNS."""

from collections.abc import Iterable

import pytest

from taos.research.browser.hosts import AddressGuard, HostAllowlist, UrlPolicy, parse_allowlist
from taos.research.errors import ResearchError


def _resolver(table: dict[str, list[str]]):
    def resolve(host: str) -> Iterable[str]:
        if host not in table:
            raise OSError("no such host")
        return table[host]

    return resolve


PUBLIC = _resolver(
    {
        "www.binance.com": ["93.184.216.34"],
        "binance.com": ["93.184.216.35"],
        "cdn.example.net": ["2606:4700::6810:84e5"],
        "evil-rebind.example.net": ["10.1.2.3"],
        "tailnet.example.net": ["100.101.102.103"],
        "mixed.example.net": ["93.184.216.36", "192.168.1.1"],
    }
)


# --- parser allowlist ------------------------------------------------------------------------


def test_parser_accepts_exact_hosts_and_subdomain_wildcards() -> None:
    allowlist = parse_allowlist(["WWW.Binance.com.", "*.tokenunlocks.app"])

    assert allowlist.exact == frozenset({"www.binance.com"})
    assert allowlist.suffixes == frozenset({"tokenunlocks.app"})


@pytest.mark.parametrize(
    "entry",
    ["*", "*.com", "com", "*.*.example.com", "exa*mple.com", "127.0.0.1", "[::1]", "a b.com",
     "https://www.binance.com", "www.binance.com/path", "", "-bad.example.com", "*example.com"],
)  # fmt: skip
def test_parser_rejects_free_wildcards_ips_and_garbage(entry: str) -> None:
    with pytest.raises(ValueError, match="host"):
        parse_allowlist([entry])


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("www.binance.com", True),
        ("binance.com", False),  # persis: domain induk tidak ikut
        ("api.www.binance.com", False),  # persis: subdomain tidak ikut
        ("app.tokenunlocks.app", True),
        ("a.b.tokenunlocks.app", True),
        ("tokenunlocks.app", False),  # *.domain = subdomain saja
        ("eviltokenunlocks.app", False),  # bukan substring
        ("tokenunlocks.app.evil.test", False),
        ("WWW.BINANCE.COM.", True),
    ],
)
def test_allowlist_matching(host: str, allowed: bool) -> None:
    allowlist = parse_allowlist(["www.binance.com", "*.tokenunlocks.app"])

    assert allowlist.allows(host) is allowed


def test_empty_allowlist_allows_nothing() -> None:
    allowlist = parse_allowlist([])

    assert allowlist.empty
    assert not allowlist.allows("www.binance.com")


# --- penjaga alamat --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["100.64.0.1", "100.127.255.254", "::1", "fd00::1", "169.254.169.254", "127.0.0.1",
     "10.0.0.1", "192.168.1.1", "172.16.0.1", "0.0.0.0",  # noqa: S104 "fe80::1", "::ffff:127.0.0.1",
     "fd7a:115c:a1e0::1", "2130706433", "0x7f.1"],
)  # fmt: skip
def test_guard_blocks_non_public_literals(host: str) -> None:
    with pytest.raises(ResearchError, match="blocked address") as caught:
        AddressGuard(PUBLIC).check(host)

    assert caught.value.code == "invalid_input"


@pytest.mark.parametrize(
    "host", ["evil-rebind.example.net", "tailnet.example.net", "mixed.example.net"]
)
def test_guard_blocks_names_that_resolve_to_private_addresses(host: str) -> None:
    with pytest.raises(ResearchError, match="blocked address"):
        AddressGuard(PUBLIC).check(host)


@pytest.mark.parametrize("host", ["localhost", "metadata.google.internal", "router.lan"])
def test_guard_blocks_local_names_before_resolving(host: str) -> None:
    resolved: list[str] = []

    def spy(name: str) -> Iterable[str]:
        resolved.append(name)
        return ["93.184.216.34"]

    with pytest.raises(ResearchError, match="blocked address"):
        AddressGuard(spy).check(host)
    assert resolved == []


def test_guard_allows_public_names_and_caches_resolution() -> None:
    calls: list[str] = []

    def counting(host: str) -> Iterable[str]:
        calls.append(host)
        return ["93.184.216.34"]

    guard = AddressGuard(counting)
    guard.check("www.binance.com")
    guard.check("www.binance.com")

    assert calls == ["www.binance.com"]


def test_unresolvable_host_is_blocked_not_allowed() -> None:
    with pytest.raises(ResearchError):
        AddressGuard(PUBLIC).check("nope.example.org")


def test_non_public_endpoint_needs_the_exact_test_allowance() -> None:
    guard = AddressGuard(PUBLIC, allowed_endpoints=frozenset({("127.0.0.1", 8080)}))

    assert guard.vet("127.0.0.1", 8080) == "127.0.0.1"
    for host, port in (("127.0.0.1", 8081), ("127.0.0.1", None), ("10.0.0.1", 8080)):
        with pytest.raises(ResearchError):
            guard.vet(host, port)


@pytest.mark.parametrize("port", [22, 8080, 8443, 9222, 0])
def test_only_standard_ports_on_public_hosts(port: int) -> None:
    with pytest.raises(ResearchError, match="blocked port"):
        AddressGuard(PUBLIC).vet("www.binance.com", port)


def test_vet_returns_the_checked_address_and_never_resolves_twice() -> None:
    answers = iter([["93.184.216.34"], ["10.0.0.1"]])  # rebinding: publik lalu privat
    calls: list[str] = []

    def rebinding(host: str) -> Iterable[str]:
        calls.append(host)
        return next(answers)

    guard = AddressGuard(rebinding)

    assert guard.vet("rebind.example.net", 443) == "93.184.216.34"
    assert guard.vet("rebind.example.net", 443) == "93.184.216.34"
    assert calls == ["rebind.example.net"]


# --- kebijakan URL ---------------------------------------------------------------------------


def _policy() -> UrlPolicy:
    return UrlPolicy(parse_allowlist(["www.binance.com"]), AddressGuard(PUBLIC))


def test_document_on_allowlisted_public_host_passes() -> None:
    url = _policy().check_document("https://www.binance.com/en/support/announcement")

    assert url == "https://www.binance.com/en/support/announcement"


@pytest.mark.parametrize(
    "url",
    ["https://binance.com/", "https://www.binance.com.evil.test/", "https://evil.test/"],
)  # fmt: skip
def test_document_outside_allowlist_is_blocked_host(url: str) -> None:
    with pytest.raises(ResearchError, match="blocked host") as caught:
        _policy().check_document(url)

    assert caught.value.code == "invalid_input"


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi", "ftp://www.binance.com/",
     "https://user:pw@www.binance.com/", "https://www.binance.com@evil.test/",
     "https://www.binance.com:8443/", "chrome://settings", "https://www.binance.com\\@x/"],
)  # fmt: skip
def test_document_with_bad_scheme_credentials_or_port_is_rejected(url: str) -> None:
    with pytest.raises(ResearchError):
        _policy().check_document(url)


def test_allowlisted_host_that_resolves_private_is_still_blocked() -> None:
    policy = UrlPolicy(parse_allowlist(["evil-rebind.example.net"]), AddressGuard(PUBLIC))

    with pytest.raises(ResearchError, match="blocked address"):
        policy.check_document("https://evil-rebind.example.net/")


def test_subresources_may_come_from_other_public_hosts_but_never_private() -> None:
    policy = _policy()
    policy.check_subresource("https://cdn.example.net/app.js")
    policy.check_subresource("data:image/png;base64,AAAA")
    policy.check_subresource("blob:https://www.binance.com/1234")
    blocked = (
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/x",
        "https://tailnet.example.net/",
        "http://100.64.0.1/",
        "file:///etc/hosts",
    )
    for url in blocked:
        with pytest.raises(ResearchError):
            policy.check_subresource(url)


def test_host_allowlist_can_be_built_directly_for_tests() -> None:
    allowlist = HostAllowlist(frozenset({"127.0.0.1"}), frozenset())

    assert allowlist.allows("127.0.0.1")
