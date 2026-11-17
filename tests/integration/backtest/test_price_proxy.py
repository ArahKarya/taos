"""Backtest perps dengan `--price-proxy binance-spot`: harga + ATR dari Data Hub, tanpa jaringan.

Tanpa opsi itu perilaku tidak berubah (riwayat dari venue perps). Hub yang tidak menutupi rentang
menggagalkan run dengan pesan jelas, tidak jatuh ke API bursa.
"""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from taos.backtest import command
from taos.backtest.command import BacktestRequest, backtest_profile
from taos.backtest.harness import WalkForwardPlan
from taos.backtest.harness_command import HarnessRequest, sweep_profile, walkforward_profile
from taos.cli import app
from taos.config.profile import init_profile
from taos.datahub.names import Month, hub_root, to_ms
from taos.datahub.rows import Row
from taos.datahub.store import HubStore
from taos.domain.types import Candle, MarketRules
from tests.integration.backtest import scenario as sc
from tests.integration.backtest.test_data_hub import _fill_hub

D = Decimal
H = sc.HOUR
PERP = "BTC/USDC:USDC"
PERP_RULES = MarketRules(PERP, "BTC", "USDC", D("0.01"), D("0.00001"), D("0.00001"), D(5))
NOW = sc.T0 + timedelta(days=30)
PROXY = "binance-spot"
cli = CliRunner()


class PerpSource:
    """Venue perps (Hyperliquid) palsu: riwayatnya hanya dipakai TANPA proxy."""

    venue = "hyperliquid"

    def __init__(self) -> None:
        spot = [*sc.flat(30, start=-30), *sc.stop_case()]
        self.rows = [replace(c, venue="hyperliquid", symbol=PERP) for c in spot]
        self.calls = 0

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        self.calls += 1
        rows = [replace(c, timeframe=timeframe) for c in self.rows if timeframe == "1h"]
        return [c for c in rows if since is None or c.open_time >= since][:limit]

    def market_rules(self, symbol: str) -> MarketRules:
        assert symbol == PERP
        return PERP_RULES


def _profile(*, market: str = "perp") -> None:
    paths = init_profile("demo").paths
    symbol, quote = (PERP, "USDC") if market == "perp" else (sc.SYMBOL, "USDT")
    paths.config.write_text(
        f"base_currency: {quote}\nequity_allocation: 1000\nvenues:\n  paper:\n    type: paper\n"
        f"    market: {market}\nrisk:\n  allowlist:\n    paper: ['{symbol}']\n",
        encoding="utf-8",
    )
    folder = paths.skills / "tiny-breakout"
    folder.mkdir()
    text = sc.SKILL.format(name="tiny-breakout", mode="script")
    (folder / "SKILL.md").write_text(text.replace("[BTC/USDT]", f"['{symbol}']"))


def _spot_hub(*, drop_after: int | None = None) -> None:
    rows = [*sc.flat(30, start=-30), *sc.stop_case()]
    cut = None if drop_after is None else sc.T0 + H * drop_after
    _fill_hub(rows, drop=lambda c: cut is not None and c.open_time >= cut)


def _fill_hub_4h() -> None:
    """Hanya seri 4h (tanpa 1h): cukup untuk timeframe strategi 4h, tidak untuk ATR 1h."""
    store = HubStore(hub_root())
    by_month: dict[Month, list[Row]] = {}
    for i in range(-12, 6):
        at = sc.T0 + H * 4 * i
        by_month.setdefault(Month.of(at), []).append(
            Row(to_ms(at), D(100), D(101), D(99), D(100), D(10))
        )
    for month, rows in by_month.items():
        store.write_month("binance", sc.SYMBOL, "4h", month, rows, seal=None)


def _run(
    source: PerpSource, *, proxy: str | None, as_json: bool = True, timeframe: str | None = None
) -> tuple[int, str]:
    lines: list[str] = []
    request = BacktestRequest(
        profile="demo", strategy="tiny-breakout", start=sc.START, end=sc.T0 + H * 24,
        slippage_bps=D(0), price_proxy=proxy, timeframe=timeframe,
    )  # fmt: skip
    code = backtest_profile(request, source=source, write=lines.append, as_json=as_json,
                            now=lambda: NOW)  # fmt: skip
    return code, "\n".join(lines)


def test_proxy_prices_the_perp_from_the_hub_without_touching_the_venue() -> None:
    _profile()
    _spot_hub()
    source = PerpSource()

    code, out = _run(source, proxy=PROXY)

    assert code == 0, out
    assert source.calls == 0  # tidak ada riwayat dari venue perps maupun jaringan
    payload = json.loads(out)
    assert payload["metrics"]["trades"] == 1
    assert payload["trades"][0]["symbol"] == PERP
    assert not any("R12" in r["reason"] for r in payload["rejections"])
    proxy = payload["price_proxy"]
    assert proxy["source"] == PROXY
    assert {"symbol": PERP, "proxy": "BTC/USDT", "timeframe": "1h"} in proxy["series"]
    assert proxy["funding_simulated"] is False
    assert proxy["basis_simulated"] is False
    assert any("Binance spot" in n and "funding" in n for n in payload["notes"])
    assert any("local Data Hub" in n for n in payload["notes"])


def test_text_report_puts_the_proxy_warning_under_the_title() -> None:
    _profile()
    _spot_hub()

    code, out = _run(PerpSource(), proxy=PROXY, as_json=False)

    assert code == 0, out
    second = out.splitlines()[1]
    assert second.startswith("PRICE PROXY:")
    assert "NOT simulated" in second


def test_without_the_flag_nothing_changes() -> None:
    _profile()
    _spot_hub()
    source = PerpSource()

    code, out = _run(source, proxy=None)

    assert code == 0, out
    assert source.calls > 0
    payload = json.loads(out)
    assert "price_proxy" not in payload
    assert not any("PRICE PROXY" in n for n in payload["notes"])


def test_incomplete_hub_fails_instead_of_falling_back() -> None:
    _profile()
    _spot_hub(drop_after=10)  # hub basi: ekor rentang tidak ada
    source = PerpSource()

    code, out = _run(source, proxy=PROXY)

    assert code == 1
    assert "Data Hub does not cover BTC/USDT 1h" in out
    assert "taos data backfill --symbol BTC/USDT" in out
    assert source.calls == 0


def test_strategy_timeframe_comes_from_the_hub_too() -> None:
    _profile()
    _spot_hub()  # hanya 1h

    code, out = _run(PerpSource(), proxy=PROXY, timeframe="4h")

    assert code == 1
    assert "Data Hub does not cover BTC/USDT 4h" in out


def test_atr_series_comes_from_the_hub_too() -> None:
    _profile()
    _fill_hub_4h()  # timeframe strategi ada, ATR 1h tidak

    code, out = _run(PerpSource(), proxy=PROXY, timeframe="4h")

    assert code == 1
    assert "Data Hub does not cover BTC/USDT 1h" in out


def test_proxy_is_refused_for_a_spot_profile() -> None:
    _profile(market="spot")
    _spot_hub()

    code, out = _run(PerpSource(), proxy=PROXY)

    assert code == 1
    assert "perp" in out


def _harness(proxy: str | None, *grid: str) -> HarnessRequest:
    base = BacktestRequest(
        profile="demo", strategy="tiny-breakout", start=sc.START, end=sc.T0 + H * 24,
        slippage_bps=D(0), price_proxy=proxy,
    )  # fmt: skip
    return HarnessRequest(base=base, grid=grid, min_trades=0)


def test_sweep_json_and_text_carry_the_proxy() -> None:
    _profile()
    _spot_hub()
    source = PerpSource()
    request = _harness(PROXY, "stop.pct=10,20")

    lines: list[str] = []
    code = sweep_profile(request, source=source, write=lines.append, as_json=True, now=lambda: NOW)
    assert code == 0, lines
    assert json.loads(lines[0])["price_proxy"]["source"] == PROXY

    text: list[str] = []
    assert sweep_profile(request, source=source, write=text.append, now=lambda: NOW) == 0
    assert text[1].startswith("PRICE PROXY:")
    assert source.calls == 0


def test_walkforward_json_carries_the_proxy_and_misses_no_window() -> None:
    _profile()
    _spot_hub()
    source = PerpSource()
    plan = WalkForwardPlan(train=H * 2, test=H * 2)

    lines: list[str] = []
    code = walkforward_profile(_harness(PROXY), plan, source=source, write=lines.append,
                               as_json=True, now=lambda: NOW)  # fmt: skip

    assert code == 0, lines
    payload = json.loads(lines[0])
    assert payload["price_proxy"]["funding_simulated"] is False
    assert payload["windows"]
    assert all(w["skipped_reason"] is None for w in payload["windows"])
    assert source.calls == 0


def test_cli_accepts_the_proxy_and_rejects_unknown_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _profile()
    _spot_hub()
    monkeypatch.setattr(command, "public_source", lambda *_a, **_kw: PerpSource())
    args = ["backtest", "tiny-breakout", "--profile", "demo", "--from", "2026-01-01T20:00",
            "--to", "2026-01-02", "--slippage-bps", "0", "--json"]  # fmt: skip

    ok = cli.invoke(app, [*args, "--price-proxy", PROXY])
    bad = cli.invoke(app, [*args, "--price-proxy", "spot"])

    assert ok.exit_code == 0, ok.output
    assert json.loads(ok.output)["price_proxy"]["source"] == PROXY
    assert bad.exit_code == 1
    assert "--price-proxy must be 'binance-spot'" in bad.output
