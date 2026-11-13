"""B65 §1: `taos doctor` melaporkan kanal browser mati/hidup, chromium, dan allowlist kosong."""

from taos.config.schema import TaosConfig
from taos.doctor_browser import check_browser


def _config(**browser: object) -> TaosConfig:
    return TaosConfig.model_validate({"research": {"browser": browser}})


def test_disabled_is_ok_and_says_off() -> None:
    result = check_browser(TaosConfig(), finder=lambda _p: None)

    assert result.name == "research_browser"
    assert result.status == "ok"
    assert "disabled" in result.detail


def test_enabled_without_chromium_warns_with_fix() -> None:
    result = check_browser(_config(enabled=True, hosts=["www.binance.com"]), finder=lambda _p: None)

    assert result.status == "warn"
    assert "chromium not found" in result.detail
    assert result.fix is not None
    assert "chromium_path" in result.fix


def test_enabled_with_empty_allowlist_warns() -> None:
    result = check_browser(_config(enabled=True), finder=lambda _p: "/usr/bin/chromium")

    assert result.status == "warn"
    assert "allowlist is empty" in result.detail


def test_enabled_and_ready_names_the_binary_and_host_count() -> None:
    config = _config(enabled=True, hosts=["www.binance.com", "*.tokenunlocks.app"])

    result = check_browser(config, finder=lambda _p: "/usr/bin/chromium")

    assert result.status == "ok"
    assert "/usr/bin/chromium" in result.detail
    assert "2 host" in result.detail
