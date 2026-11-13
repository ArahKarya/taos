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
