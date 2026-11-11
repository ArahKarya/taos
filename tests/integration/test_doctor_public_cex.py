"""`taos doctor` Indodax/Tokocrypto (B50): offline mengenali venue, `--live` cek data publik."""

from decimal import Decimal

import httpx

from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import VenueConfig
from taos.doctor import CheckResult, DoctorReport, run_doctor
from taos.marketdata.public_cex import PublicCex
from taos.marketdata.source import MarketDataError, MarketDataSource
from tests.integration.test_runtime_public_cex import IdrSource

D = Decimal
CONFIG = """base_currency: IDR
equity_allocation: 100000000
venues:
  indodax:
    type: paper
    exchange: indodax
risk:
  allowlist:
    indodax: [BTC/IDR]
  max_price_age_s: 35
  stop_attach_timeout_s: 35
"""


def _init() -> ProfilePaths:
    paths = init_profile("idr").paths
    paths.config.write_text(CONFIG, encoding="utf-8")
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
        raise MarketDataError("network error: ConnectError", transient=True)


def test_offline_names_the_venue_and_its_limits() -> None:
    _init()
    check = _by_name(run_doctor("idr"))["indodax:venue"]

    assert check.status == "ok"
    assert "live orders are not supported yet (B50)" in check.detail


def test_live_reports_public_data_in_idr() -> None:
    _init()
    seen: list[str] = []

    def factory(cex: PublicCex, venue: VenueConfig) -> MarketDataSource:
        seen.append(f"{cex.exchange}:{venue.exchange}")
        return IdrSource()

    report = run_doctor("idr", live=True, cex_source_factory=factory, llm_http=_offline_llm())
    check = _by_name(report)["indodax:BTC/IDR"]

    assert seen == ["indodax:indodax"]
    assert check.status == "ok"
    assert "bid 1,335,057,000 / ask 1,336,482,000 IDR" in check.detail
    assert "tick 1,000 · min order 10,000 IDR" in check.detail


def test_live_failure_points_at_the_network_path() -> None:
    _init()
    report = run_doctor(
        "idr", live=True, cex_source_factory=lambda _c, _v: DownSource(), llm_http=_offline_llm()
    )
    check = _by_name(report)["indodax:BTC/IDR"]

    assert check.status == "fail"
    assert "ConnectError" in check.detail
    assert check.fix is not None
    assert "https://indodax.com" in check.fix
    assert not report.ok
