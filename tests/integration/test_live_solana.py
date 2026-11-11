"""F7-3 (#130): perakitan venue Solana live — penolakan start fail-closed dan `signer-selftest`."""

from decimal import Decimal

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import init_profile, profile_paths
from taos.live_runtime import build_live_runtime
from taos.live_solana import SolanaParts, selftest_profile, selftest_rpc_url
from taos.runtime import RuntimeConfigError
from taos.venues.base import OrderRequest
from taos.venues.solana_selftest import MAINNET_GENESIS, SelftestRefusedError
from tests.acceptance.test_s8_dex import REGISTRY, RISK, DevnetChain, _source
from tests.integration.venues.solana_live_fakes import Clock, FakeBuilder, FakeChain, FakeSigner
from tests.unit.marketdata.jupiter_fake import FakeJupiter

D = Decimal


def _profile(extra: str = "") -> None:
    paths = init_profile("sl").paths
    paths.config.write_text(
        "mode: live_micro\nequity_allocation: 1000\nbase_currency: USDC\nvenues:\n  jup:\n"
        f"    type: solana\n    chain: solana\n    quote_notional: 400\n{extra}{REGISTRY}{RISK}",
        encoding="utf-8",
    )


def _build(chain: FakeChain, signer: FakeSigner) -> None:
    clock = Clock()
    parts = SolanaParts(signer, chain, FakeBuilder())
    build_live_runtime("sl", source=_source(FakeJupiter(), clock), clock=clock, with_cache=False,
                       solana_factory=lambda _p, _v: parts)  # fmt: skip


def test_start_refuses_an_rpc_on_another_cluster() -> None:
    _profile()
    chain = FakeChain(Clock())
    chain.genesis = MAINNET_GENESIS  # config: devnet

    with pytest.raises(RuntimeConfigError, match="not Solana devnet"):
        _build(chain, FakeSigner())


def test_start_refuses_without_a_running_signer() -> None:
    _profile()

    with pytest.raises(RuntimeConfigError, match="taos signer"):
        _build(FakeChain(Clock()), FakeSigner(unavailable=True))


@pytest.mark.parametrize(
    ("venue_flag", "signer_flag"), [("true", "false"), ("false", "true"), ("false", "false")]
)
def test_live_swaps_need_both_flags(venue_flag: str, signer_flag: str) -> None:
    _profile(f"    live_swaps_acknowledged: {venue_flag}\n")
    config = profile_paths("sl").config
    config.write_text(config.read_text() + f"signer:\n  allow_swap: {signer_flag}\n")
    clock, signer = Clock(), FakeSigner()
    chain = FakeChain(clock)
    parts = SolanaParts(signer, chain, FakeBuilder())
    runtime, note = build_live_runtime(
        "sl", source=_source(FakeJupiter(), clock), clock=clock, with_cache=False,
        solana_factory=lambda _p, _v: parts,
    )  # fmt: skip
    try:
        ack = runtime.venue.place(OrderRequest("x1", "SOL/USDC", "buy", "market", D("0.1")))
    finally:
        runtime.close()

    assert "DISABLED" in note
    assert not ack.accepted
    assert "live swaps are disabled" in ack.reason
    assert signer.contexts == []
    assert chain.sent == []


def test_both_flags_enable_live_swaps() -> None:
    _profile("    live_swaps_acknowledged: true\n")
    config = profile_paths("sl").config
    config.write_text(config.read_text() + "signer:\n  allow_swap: true\n")
    clock = Clock()
    parts = SolanaParts(FakeSigner(), FakeChain(clock), FakeBuilder())
    runtime, note = build_live_runtime(
        "sl", source=_source(FakeJupiter(), clock), clock=clock, with_cache=False,
        solana_factory=lambda _p, _v: parts,
    )  # fmt: skip
    runtime.close()

    assert "live swaps ENABLED" in note


def test_selftest_uses_the_profile_rpc_and_refuses_mainnet() -> None:
    _profile("    cluster: mainnet\n")
    chain = DevnetChain(Clock())
    chain.genesis = MAINNET_GENESIS

    with pytest.raises(SelftestRefusedError, match="devnet only"):
        selftest_profile("sl", rpc=chain, signer=FakeSigner())


def test_selftest_rpc_defaults_to_devnet() -> None:
    from taos.config.schema import TaosConfig  # noqa: PLC0415

    assert selftest_rpc_url(TaosConfig()) == "https://api.devnet.solana.com"


def test_selftest_cli_reports_a_missing_signer() -> None:
    _profile()

    result = CliRunner().invoke(app, ["signer-selftest", "--profile", "sl"])

    assert result.exit_code == 1
    assert "selftest not run" in result.output
