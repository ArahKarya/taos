"""B65 §1: konfigurasi `research.browser` (operator saja), mati secara default."""

import pytest
from pydantic import ValidationError

from taos.config.schema import TaosConfig


def _browser(**values: object) -> TaosConfig:
    return TaosConfig.model_validate({"research": {"browser": values}})


def test_browser_is_off_by_default_with_contract_defaults() -> None:
    browser = TaosConfig().research.browser

    assert browser.enabled is False
    assert browser.hosts == ()
    assert browser.chromium_path is None
    assert (browser.action_timeout_s, browser.session_timeout_s) == (20, 90)
    assert browser.max_text_chars == 20000


def test_hosts_accept_exact_and_subdomain_wildcards() -> None:
    browser = _browser(enabled=True, hosts=["www.binance.com", "*.tokenunlocks.app"]).research

    assert browser.browser.hosts == ("www.binance.com", "*.tokenunlocks.app")


@pytest.mark.parametrize("host", ["*", "*.com", "10.0.0.1", "https://x.com", "Bad Host.com"])
def test_free_wildcards_ips_and_urls_are_rejected(host: str) -> None:
    with pytest.raises(ValidationError):
        _browser(hosts=[host])


@pytest.mark.parametrize(
    "host",
    ["*.co.uk", "*.com.au", "*.co.id", "*.or.id", "*.ac.id", "*.go.id", "*.web.id", "*.my.id",
     "*.co.jp", "*.com.br", "*.com.sg", "*.github.io", "*.githubusercontent.com", "*.pages.dev",
     "*.vercel.app", "*.netlify.app", "*.herokuapp.com", "*.web.app", "*.firebaseapp.com",
     "*.appspot.com", "*.blogspot.com", "*.workers.dev", "*.cloudfront.net", "*.s3.amazonaws.com",
     "*.azurewebsites.net", "*.glitch.me", "*.repl.co", "*.onrender.com", "*.fly.dev",
     "*.ngrok.io", "*.ngrok-free.app", "*.trycloudflare.com", "*.GitHub.IO."],
)  # fmt: skip
def test_wildcards_over_public_suffixes_and_shared_hosting_are_rejected(host: str) -> None:
    # Review R2 M3: `*.github.io` = semua situs pengguna GitHub, bukan satu situs.
    with pytest.raises(ValidationError, match=r"public suffix|shared"):
        _browser(hosts=[host])


@pytest.mark.parametrize(
    "host",
    ["tokocrypto.co.id", "www.bbc.co.uk", "binance.github.io", "*.binance.github.io",
     "my-app.vercel.app", "*.tokocrypto.co.id", "*.example.com.au"],
)  # fmt: skip
def test_exact_hosts_and_deeper_wildcards_on_those_domains_stay_allowed(host: str) -> None:
    assert _browser(hosts=[host]).research.browser.hosts == (host,)


def test_hosts_field_description_documents_the_suffix_rule() -> None:
    from taos.config.browser_schema import BrowserChannelConfig  # noqa: PLC0415

    description = BrowserChannelConfig.model_fields["hosts"].description or ""
    assert "public suffix" in description


@pytest.mark.parametrize(
    ("field", "value"),
    [("action_timeout_s", 4), ("action_timeout_s", 61), ("session_timeout_s", 9),
     ("session_timeout_s", 301), ("max_text_chars", 1999), ("max_text_chars", 100001),
     ("action_timeout_s", "20"), ("enabled", "yes")],
)  # fmt: skip
def test_bounds_are_enforced(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _browser(**{field: value})


def test_chromium_path_must_be_absolute() -> None:
    assert _browser(chromium_path="/usr/bin/chromium").research.browser.chromium_path == (
        "/usr/bin/chromium"
    )
    with pytest.raises(ValidationError):
        _browser(chromium_path="chromium")


def test_unknown_keys_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _browser(allow_forms=True)
