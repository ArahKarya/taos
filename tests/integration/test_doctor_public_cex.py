"""`taos doctor` Indodax/Tokocrypto (B50): modul doctor bersama bursa data-publik."""

import httpx

from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import VenueConfig
from taos.doctor import CheckResult, DoctorReport, run_doctor
from taos.marketdata.source import MarketDataError, MarketDataSource
from tests.integration.test_runtime_public_cex import IdrSource

CONFIG = """mode: {mode}
base_currency: IDR
equity_allocation: 100000000
venues:
  indodax:
    type: {type}
    exchange: indodax
risk:
  allowlist:
    indodax: [BTC/IDR]
  max_price_age_s: 35
  stop_attach_timeout_s: 35
  max_micro_order_quote: 250000  # wajib untuk live_micro IDR (B50, risk base currency)
"""
LABEL = "indodax:public (indodax)"


def _init(mode: str = "shadow", venue_type: str = "ccxt") -> ProfilePaths:
    paths = init_profile("idr").paths
    paths.config.write_text(CONFIG.format(mode=mode, type=venue_type), encoding="utf-8")
    return paths


def _offline_llm() -> httpx.Client:
    """Cek LLM `--live` tidak boleh menyentuh jaringan di test."""

    def refuse(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    return httpx.Client(transport=httpx.MockTransport(refuse))


def _by_name(report: DoctorReport) -> dict[str, CheckResult]:
    return {check.name: check for check in report.checks}


class DownSource(IdrSource):
    def quote(self, symbol: str):  # type: ignore[no-untyped-def]
        raise MarketDataError("Indodax returned 403: access denied", transient=False)


def test_offline_flags_live_micro_without_adapter() -> None:
    _init(mode="live_micro")
    check = _by_name(run_doctor("idr"))["indodax:live_adapter"]

    assert check.status == "fail"
    assert "adapter live belum ada" in check.detail


def test_paper_profile_has_no_adapter_failure() -> None:
    _init(mode="paper", venue_type="paper")

    assert not any(name.endswith(":live_adapter") for name in _by_name(run_doctor("idr")))


def test_live_reports_public_data_in_idr() -> None:
    _init()
    seen: list[str] = []

    def factory(venue: VenueConfig, _base_url: str | None) -> MarketDataSource:
        seen.append(str(venue.exchange))
        return IdrSource()

    report = run_doctor("idr", live=True, public_factory=factory, llm_http=_offline_llm())
    check = _by_name(report)[LABEL]

    assert seen == ["indodax"]
    assert check.status == "ok"
    assert "bid 1,335,057,000 ask 1,336,482,000" in check.detail
    assert "BTC/IDR tick 1,000" in check.detail
    assert "min order 10,000 IDR" in check.detail


def test_live_failure_points_at_the_indodax_network_path() -> None:
    _init()
    report = run_doctor(
        "idr", live=True, public_factory=lambda _v, _u: DownSource(), llm_http=_offline_llm()
    )
    check = _by_name(report)[LABEL]

    assert check.status == "fail"
    assert "403" in check.detail
    assert check.fix is not None
    assert "https://indodax.com" in check.fix
    assert "B19" in check.fix
    assert not report.ok
