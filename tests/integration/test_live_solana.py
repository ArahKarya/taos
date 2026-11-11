"""F7-3 (#130): perakitan venue Solana live — penolakan start fail-closed dan `signer-selftest`."""

from decimal import Decimal

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config.loader import load_config
from taos.config.profile import init_profile, profile_paths
from taos.live_runtime import build_live_runtime
from taos.live_solana import (
    SolanaParts,
    resolve_rpc_url,
    rpc_host,
    selftest_profile,
    selftest_rpc_url,
)
from taos.runtime import RuntimeConfigError
from taos.venues.base import OrderRequest
from taos.venues.solana_selftest import MAINNET_GENESIS, SelftestRefusedError
from tests.acceptance.test_s8_dex import REGISTRY, RISK, DevnetChain, _source
from tests.integration.venues.solana_live_fakes import (
    USDC_MINT,
    Clock,
    FakeBuilder,
    FakeChain,
    FakeSigner,
)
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
    _profile(f"    cluster: mainnet\n    live_swaps_acknowledged: {venue_flag}\n")
    config = profile_paths("sl").config
    config.write_text(config.read_text() + f"signer:\n  allow_swap: {signer_flag}\n")
    clock, signer = Clock(), FakeSigner()
    chain = FakeChain(clock, genesis=MAINNET_GENESIS)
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
    _profile("    cluster: mainnet\n    live_swaps_acknowledged: true\n")
    config = profile_paths("sl").config
    config.write_text(config.read_text() + "signer:\n  allow_swap: true\n")
    clock = Clock()
    parts = SolanaParts(FakeSigner(), FakeChain(clock, genesis=MAINNET_GENESIS), FakeBuilder())
    runtime, note = build_live_runtime(
        "sl", source=_source(FakeJupiter(), clock), clock=clock, with_cache=False,
        solana_factory=lambda _p, _v: parts,
    )  # fmt: skip
    runtime.close()

    assert "live swaps ENABLED" in note
    assert "WARNING" not in note


def test_start_warns_about_tokens_outside_the_ata() -> None:
    _profile("    cluster: mainnet\n")
    clock = Clock()
    chain = FakeChain(clock, genesis=MAINNET_GENESIS)
    chain.extra_units[USDC_MINT] = 5_000_000  # USDC di akun token bukan ATA
    parts = SolanaParts(FakeSigner(), chain, FakeBuilder())
    runtime, note = build_live_runtime(
        "sl", source=_source(FakeJupiter(), clock), clock=clock, with_cache=False,
        solana_factory=lambda _p, _v: parts,
    )  # fmt: skip
    runtime.close()

    assert "WARNING USDC" in note
    assert "NOT counted" in note


def test_selftest_uses_the_profile_rpc_and_refuses_mainnet() -> None:
    _profile("    cluster: mainnet\n")
    chain = DevnetChain(Clock())
    chain.genesis = MAINNET_GENESIS

    with pytest.raises(SelftestRefusedError, match="devnet only"):
        selftest_profile("sl", rpc=chain, signer=FakeSigner())


def test_selftest_rpc_defaults_to_devnet() -> None:
    from taos.config.schema import TaosConfig  # noqa: PLC0415

    paths = init_profile("plain").paths
    assert selftest_rpc_url(TaosConfig(), paths) == "https://api.devnet.solana.com"


KEYED = "https://rpc.example.com/v1/secret-path-key?api-key=SECRET123"


def test_rpc_url_with_a_provider_key_comes_from_the_env_file() -> None:
    _profile("    rpc_url_env: SOLANA_RPC_URL\n")
    paths = profile_paths("sl")
    paths.env.write_text(f"SOLANA_RPC_URL={KEYED}\n", encoding="utf-8")
    paths.env.chmod(0o600)

    assert resolve_rpc_url(paths, load_config(paths.config).venues["jup"]) == KEYED
    assert rpc_host(KEYED) == "https://rpc.example.com"


def test_wrong_cluster_message_never_shows_the_rpc_url_key() -> None:
    _profile("    rpc_url: https://rpc.example.com/v1/secret-path-key\n")
    chain = FakeChain(Clock(), genesis=MAINNET_GENESIS)

    with pytest.raises(RuntimeConfigError) as caught:
        _build(chain, FakeSigner())

    assert "rpc.example.com" in str(caught.value)
    assert "secret-path-key" not in str(caught.value)


def test_selftest_cli_reports_a_missing_signer() -> None:
    _profile()

    result = CliRunner().invoke(app, ["signer-selftest", "--profile", "sl"])

    assert result.exit_code == 1
    assert "selftest not run" in result.output
