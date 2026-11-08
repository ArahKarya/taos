"""R10/R17: URL publik, pencocokan host berbasis parse, dan pembersih rahasia."""

import pytest

from taos.research.errors import ResearchError
from taos.research.urls import ensure_resolves_public, host_matches, normalize_public_url, scrub


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost:8080/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/",
        "http://10.0.0.5/",
        "http://[::1]/",
        "http://[fe80::1%25eth0]/",
        "http://2130706433/",  # 127.0.0.1 dalam desimal
        "http://0177.0.0.1/",  # oktal
        "http://0x7f.1/",
        "file:///etc/passwd",
        "ftp://example.com/",
        "gopher://example.com/",
        "https://user:pass@example.com/",
        "https://example.com@evil.test/",
        "https://router.lan/",
        "https://printer.local/",
        "https://intranet/",
        "https://exa mple.com/",
        "https://example.com\\@evil/",
        "https://example.com:99999/",
        "",
    ],
)
def test_unsafe_urls_are_rejected(url: str) -> None:
    with pytest.raises(ResearchError) as caught:
        normalize_public_url(url)
    assert caught.value.code == "invalid_input"


def test_public_url_is_normalized() -> None:
    assert normalize_public_url("Example.COM/news?a=1#frag") == "https://example.com/news?a=1"
    assert normalize_public_url("http://8.8.8.8/x") == "http://8.8.8.8/x"


def test_host_resolving_to_private_address_is_rejected() -> None:
    with pytest.raises(ResearchError, match="non-public"):
        ensure_resolves_public("rebind.example", resolver=lambda _h: ["10.1.2.3"])
    ensure_resolves_public("ok.example", resolver=lambda _h: ["93.184.216.34"])


def test_host_matching_parses_instead_of_substring() -> None:
    assert host_matches("https://github.com/a/b", ["github.com"])
    assert host_matches("https://api.github.com/x", ["github.com"])
    assert not host_matches("https://github.com.evil.test/a", ["github.com"])
    assert not host_matches("https://github.com@evil.test/a", ["github.com"])
    assert not host_matches("https://notgithub.com/a", ["github.com"])
    assert not host_matches("javascript:alert(1)", ["github.com"])


def test_scrub_removes_credentials() -> None:
    text = "GET https://bob:hunter2@api.x.com/v1?access_token=abc123&q=btc failed"
    cleaned = scrub(text)
    assert "hunter2" not in cleaned
    assert "abc123" not in cleaned
    assert "q=btc" in cleaned


@pytest.mark.parametrize(
    "url",
    [
        "http://[64:ff9b::7f00:1]/",  # NAT64 ke 127.0.0.1
        "http://[::127.0.0.1]/",  # IPv4-compatible
        "http://[::ffff:10.0.0.1]/",  # IPv4-mapped
        "http://[2002:0a00:0001::]/",  # 6to4 dari 10.0.0.1
        "https://news.example.com:8443/",  # port non-standar
        "http://news.example.com:5432/",
    ],
)
def test_embedded_private_ipv4_and_odd_ports_are_rejected(url: str) -> None:
    with pytest.raises(ResearchError):
        normalize_public_url(url)


def test_standard_port_is_accepted() -> None:
    assert normalize_public_url("https://news.example.com:443/a") == "https://news.example.com/a"


def test_international_domain_names_become_punycode() -> None:
    assert normalize_public_url("https://bücher.example/a") == "https://xn--bcher-kva.example/a"
