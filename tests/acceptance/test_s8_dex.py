"""S8 (F7, #130): penerimaan DEX Solana dengan tiruan (tanpa jaringan, tanpa dana).

1. Paper DEX: masuk, stop guardian menutup saat harga turun, panic menutup posisi.
2. Signer sungguhan lewat socket menolak transaksi di luar kebijakan; venue live yang memakainya
   menolak order (fail-closed) tanpa mengirim apa pun.
3. Venue live lewat runtime/OMS: swap dikonfirmasi -> fill dari saldo transaksi, rekonsiliasi
   saldo token vs journal, guardian menutup lewat swap; kirim tidak pasti -> tidak ada swap kedua;
   swap mati -> panic melapor posisi DEX harus ditutup manual.
4. Jalur devnet `transfer_self`: signer sungguhan -> kirim -> konfirmasi dengan RPC palsu.
"""

import base64
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from solders.hash import Hash
from solders.keypair import Keypair
from solders.transaction import VersionedTransaction

from taos.config.profile import ProfilePaths, init_profile, profile_paths
from taos.domain.onchain import Token
from taos.domain.types import Candle, OrderIntent, PriceQuote
from taos.journal import db
from taos.live_runtime import build_live_runtime
from taos.live_solana import SolanaParts, swaps_disabled_notice
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings
from taos.oms.panic import enforce, open_positions
from taos.oms.reconcile import reconcile
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.signer.app import run_signer
from taos.signer.client import SignerClient, SignerRejectedError
from taos.signer.paths import SignerPaths, signer_paths
from taos.venues.base import OrderRequest
from taos.venues.solana_dex import LiveDexSettings, SolanaDexVenue
from taos.venues.solana_jupiter import BuiltSwap
from taos.venues.solana_rpc import Blockhash, Commitment, SignatureStatus
from taos.venues.solana_selftest import MAINNET_GENESIS, SelftestRefusedError, run_transfer_self
from taos.venues.solana_swaps import SwapStore
from tests.integration.venues.solana_live_fakes import (
    Clock,
    Effect,
    FakeBuilder,
    FakeChain,
    FakeSigner,
    sig,
)
from tests.unit.marketdata.jupiter_fake import SOL_MINT, USDC_MINT, FakeJupiter
from tests.unit.signer import txbuild as tb

D = Decimal
SYMBOL = "SOL/USDC"
TOKENS = {"SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"), "USDC": Token("USDC", USDC_MINT, 6)}
REGISTRY = f"""    tokens:
      SOL: {{mint: {SOL_MINT}, decimals: 9, reference: SOL/USDT}}
      USDC: {{mint: {USDC_MINT}, decimals: 6}}
"""
RISK = f"""risk:
  max_price_age_s: 15
  stop_attach_timeout_s: 15
  max_order_pct: 20
  max_asset_exposure_pct: 20
  allowlist:
    jup: [{SYMBOL}]
"""


class Reference:
    """Candle acuan palsu (ATR 1h ~ 2) untuk Risk Engine; harga eksekusi selalu dari Jupiter."""

    venue = "binance"

    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        start = self.clock().replace(minute=0, second=0) - timedelta(hours=limit)
        return [Candle("binance", symbol, timeframe, start + timedelta(hours=i), D(83), D(84),
                       D(82), D(83), D(5)) for i in range(limit)]  # fmt: skip

    def quote(self, symbol: str) -> PriceQuote:
        raise AssertionError("SOL/USDC values its fee in SOL / at the fill price")


def _source(fake: FakeJupiter, clock: Clock) -> JupiterQuoteSource:
    return JupiterQuoteSource(
        TOKENS, Reference(clock), client=fake.client(), clock=clock, sleep=lambda _s: None,
        monotonic=lambda: clock.monotonic() * 100,  # jendela laju tidak membatasi test
        settings=JupiterSettings(quote_notional=D(400), max_quote_age=timedelta(seconds=15)),
    )  # fmt: skip


def _intent(clock: Clock, qty: str = "0.1", stop: str = "82") -> OrderIntent:
    return OrderIntent(venue="jup", symbol=SYMBOL, side="buy", type="market", qty=D(qty),
                       attached_stop_loss=D(stop), created_at=clock())  # fmt: skip


def _drop_price(runtime: TradingRuntime, fake: FakeJupiter, clock: Clock, price: str) -> None:
    fake.price = D(price)
    clock.advance(11)  # cache quote (TTL 10 s) kedaluwarsa
    runtime.feed.poll_once()
    runtime.guardian_feed.poll_once()


# --- 1. paper DEX ---------------------------------------------------------------------------


def test_paper_dex_entry_guardian_close_and_panic() -> None:
    paths = init_profile("jup").paths
    paths.config.write_text(
        "equity_allocation: 1000\nbase_currency: USDC\nvenues:\n  jup:\n    type: paper\n"
        f"    chain: solana\n    quote_notional: 400\n{REGISTRY}{RISK}", encoding="utf-8",
    )  # fmt: skip
    clock, fake = Clock(), FakeJupiter()
    runtime = build_paper_runtime("jup", source=_source(fake, clock), clock=clock,
                                  with_cache=False)  # fmt: skip
    try:
        assert runtime.oms.submit(_intent(clock)).accepted
        assert runtime.oms.journal.position("jup", SYMBOL).stop_mode == "guardian"  # type: ignore[union-attr]
        _drop_price(runtime, fake, clock, "81")
        runtime.guardian.tick()
        assert open_positions(runtime.oms) == 0

        fake.price = D("83.30")
        clock.advance(11)
        runtime.feed.poll_once()
        assert runtime.oms.submit(_intent(clock)).accepted
        runtime.oms.killswitch.activate(mode="panic", trigger="operator", actor="test")
        result = enforce(runtime.oms)

        assert result.closed == 1
        assert open_positions(runtime.oms) == 0
    finally:
        runtime.close()


# --- 2. signer sungguhan lewat socket ------------------------------------------------------

SIGNER_CONFIG = f"""
signer:
  mints:
    SOL: {{mint: {tb.WSOL}, decimals: 9, max_in_per_tx: 0.5, max_in_per_day: 1}}
    USDC: {{mint: {tb.USDC}, decimals: 6, max_in_per_tx: 50, max_in_per_day: 100}}
  max_compute_unit_price_micro_lamports: 100000
"""


@pytest.fixture
def short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # Path socket Unix dibatasi ~104 byte (macOS): TAOS_HOME pendek khusus test socket.
    home = Path(tempfile.mkdtemp(prefix="s", dir="/tmp"))
    monkeypatch.setenv("TAOS_HOME", str(home))
    yield home
    shutil.rmtree(home, ignore_errors=True)


class RunningSigner:
    """`taos signer` sungguhan (kunci uji dari test) di thread, socket di folder profil."""

    def __init__(self, keypair: Keypair) -> None:
        self.paths: ProfilePaths = init_profile("sol").paths
        self.paths.config.write_text(SIGNER_CONFIG, encoding="utf-8")
        self.spaths: SignerPaths = signer_paths(self.paths)
        self.spaths.root.mkdir(mode=0o700)
        self.spaths.key.write_text(str(keypair))
        self.spaths.key.chmod(0o600)
        self.stop = threading.Event()
        self.output: list[str] = []
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        run_signer("sol", write=self.output.append, stop=self.stop, quotes=tb.FakeQuotes())

    def __enter__(self) -> SignerClient:
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.spaths.socket.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return SignerClient.for_profile(self.paths)

    def __exit__(self, *exc: object) -> None:
        self.stop.set()
        self.thread.join(5)


class SwapFromSignerWallet(FakeBuilder):
    """Jupiter palsu yang membangun swap SOL->USDC nyata (solders) untuk wallet signer."""

    def build(self, raw_quote: str, user_public_key: str) -> BuiltSwap:
        super().build(raw_quote, user_public_key)
        wallet = tb.Pubkey.from_string(user_public_key)  # type: ignore[attr-defined]
        return BuiltSwap(tb.encode_v0(wallet, tb.sol_to_usdc(wallet)), 1000)


@pytest.mark.usefixtures("short_home")
def test_signer_refuses_out_of_policy_transactions_end_to_end(tmp_path: Path) -> None:
    keypair = Keypair()
    wallet = keypair.pubkey()
    with RunningSigner(keypair) as client:
        assert client.pubkey() == str(wallet)
        with pytest.raises(SignerRejectedError, match="swap"):  # allow_swap: false (default)
            client.sign(tb.encode_v0(wallet, tb.sol_to_usdc(wallet)), tb.swap_context())
        stranger = tb.encode_legacy(wallet, [tb.sol_transfer(wallet, tb.OTHER, 1000)])
        with pytest.raises(SignerRejectedError, match="target"):
            client.sign(stranger, tb.self_context(1000))

        clock, builder = Clock(), SwapFromSignerWallet()
        chain = FakeChain(clock)
        fake = FakeJupiter()
        source = _source(fake, clock)
        source.quote(SYMBOL)
        connection = db.open_database(tmp_path / "trades.db", "trades")
        venue = SolanaDexVenue(
            "jup", source=source, builder=builder, signer=client, rpc=chain,
            store=SwapStore(connection, "jup", clock=clock), clock=clock,
            settings=LiveDexSettings(swaps_enabled=True, slippage_bps=50,
                                     emergency_slippage_pct=D(3)),
        )  # fmt: skip
        ack = venue.place(OrderRequest("c1", SYMBOL, "sell", "market", D("0.1")))
        connection.close()

    assert not ack.accepted
    assert "signer rejected" in ack.reason
    assert builder.quotes  # transaksi dibangun dan ditolak signer...
    assert chain.sent == []  # ...dan tidak ada yang dikirim


# --- 3. venue live lewat runtime -----------------------------------------------------------


def _live_profile(*, swaps: bool, new: bool = True) -> None:
    flag = "true" if swaps else "false"
    paths = init_profile("jlive").paths if new else profile_paths("jlive")
    paths.config.write_text(
        f"mode: live_micro\nequity_allocation: 1000\nbase_currency: USDC\nvenues:\n  jup:\n"
        f"    type: solana\n    chain: solana\n    cluster: mainnet\n    quote_notional: 400\n"
        f"    live_swaps_acknowledged: {flag}\n{REGISTRY}{RISK}"
        f"signer:\n  allow_swap: {flag}\n", encoding="utf-8",
    )  # fmt: skip


class LiveRig:
    def __init__(self, *, swaps: bool = True) -> None:
        _live_profile(swaps=swaps)
        self.clock = Clock()
        self.fake = FakeJupiter()
        self.signer, self.builder = FakeSigner(), FakeBuilder()
        # Swap live hanya di mainnet (Jupiter); rantai tetap palsu.
        self.chain = FakeChain(self.clock, usdc_units=2_000_000_000, genesis=MAINNET_GENESIS)

    def runtime(self, *, reconcile_on_start: bool = True) -> TradingRuntime:
        parts = SolanaParts(self.signer, self.chain, self.builder)
        runtime, note = build_live_runtime(
            "jlive", source=_source(self.fake, self.clock), clock=self.clock, with_cache=False,
            reconcile_on_start=reconcile_on_start, solana_factory=lambda _p, _v: parts,
        )  # fmt: skip
        assert "Solana mainnet wallet" in note
        return runtime


def test_live_swap_fills_from_balances_reconciles_and_guardian_closes() -> None:
    rig = LiveRig()
    runtime = rig.runtime()
    try:
        assert runtime.oms.journal.external_balances("jup") == {"SOL": D(2), "USDC": D(1000)}
        rig.chain.next_effect = Effect(lamports=99_000_000, usdc_units=-8_330_083)
        result = runtime.oms.submit(_intent(rig.clock))
        assert result.accepted, result.reason
        runtime.oms.sync()

        position = runtime.oms.journal.position("jup", SYMBOL)
        assert position is not None
        assert position.qty == D("0.099") - D("0.000025")  # dari saldo, dikurangi fee SOL
        assert position.stop_mode == "guardian"
        assert reconcile(runtime.oms) == "ok"  # saldo token wallet == journal, eksak

        rig.chain.next_effect = Effect(lamports=-98_975_000, usdc_units=7_900_000)
        _drop_price(runtime, rig.fake, rig.clock, "80")
        runtime.guardian.tick()
        runtime.oms.sync()

        assert open_positions(runtime.oms) == 0
        assert rig.chain.sent == [sig(1), sig(2)]
        assert reconcile(runtime.oms) in {"ok", "dust_only"}  # fee jual SOL = dust
    finally:
        runtime.close()


def test_live_uncertain_send_never_doubles_the_swap() -> None:
    rig = LiveRig()
    runtime = rig.runtime()
    try:
        rig.chain.send_mode, rig.chain.land_on_send = "uncertain", False
        first = runtime.oms.submit(_intent(rig.clock))
        assert first.accepted, first.reason
        rig.clock.advance(1)
        runtime.feed.poll_once()  # harga segar lagi setelah menunggu konfirmasi

        second = runtime.oms.submit(_intent(rig.clock))

        assert second.status == "VENUE_REJECTED"
        assert "unconfirmed" in _reason(runtime, second.order_id or "")
        assert rig.chain.sent == [sig(1)]
        rig.chain.land(sig(1))
        runtime.oms.sync()
        assert runtime.oms.journal.position("jup", SYMBOL).qty > 0  # type: ignore[union-attr]
        assert rig.chain.sent == [sig(1)]
    finally:
        runtime.close()


def test_live_panic_with_swaps_disabled_reports_manual_action() -> None:
    rig = LiveRig()
    runtime = rig.runtime()
    try:
        assert runtime.oms.submit(_intent(rig.clock)).accepted
        runtime.oms.sync()
    finally:
        runtime.close()
    _live_profile(swaps=False, new=False)
    runtime = rig.runtime(reconcile_on_start=False)
    try:
        runtime.feed.poll_once()  # seperti `taos panic` darurat (operator._panic_directly)
        runtime.oms.killswitch.activate(mode="panic", trigger="operator", actor="test")
        enforce(runtime.oms)

        assert open_positions(runtime.oms) == 1
        assert rig.chain.sent == [sig(1)]  # tidak ada swap jual
        rejected = runtime.oms.journal.orders_with_status("VENUE_REJECTED")
        assert any("closed manually" in _reason(runtime, r.id) for r in rejected)
        assert "close them manually" in (swaps_disabled_notice(runtime.config) or "")
    finally:
        runtime.close()


def _reason(runtime: TradingRuntime, order_id: str) -> str:
    rows = runtime.connection.execute(
        "SELECT payload_json FROM order_events WHERE order_id = ?", (order_id,)
    ).fetchall()
    return " ".join(str(r[0]) for r in rows)


# --- 4. devnet transfer_self dengan RPC palsu ----------------------------------------------


class DevnetChain(FakeChain):
    """RPC devnet palsu: blockhash nyata (solders), transaksi mendarat saat dikirim."""

    def __init__(self, clock: Clock) -> None:
        super().__init__(clock)
        self.blockhash = str(Hash.new_unique())
        self.raw: list[str] = []

    def latest_blockhash(self) -> Blockhash:
        return Blockhash(self.blockhash, 1000)

    def send_transaction(self, signed_tx_b64: str) -> str:
        self.raw.append(signed_tx_b64)
        self.sent.append(signed_tx_b64)
        return "sent"

    def signature_status(self, signature: str) -> SignatureStatus | None:
        return SignatureStatus(7, "confirmed", None) if self.raw else None

    def get_transaction(self, signature: str, commitment: Commitment | None = None) -> None:
        return None


@pytest.mark.usefixtures("short_home")
def test_transfer_self_devnet_flow_signs_sends_and_confirms() -> None:
    keypair = Keypair()
    chain = DevnetChain(Clock())
    with RunningSigner(keypair) as client:
        report = run_transfer_self(client, chain, lamports=1000)

    assert report.ok, report
    assert (report.cluster, report.wallet) == ("devnet", str(keypair.pubkey()))
    tx = VersionedTransaction.from_bytes(base64.b64decode(chain.raw[0]))
    assert tx.verify_with_results() == [True]
    assert str(tx.message.recent_blockhash) == chain.blockhash
    assert report.signature == str(tx.signatures[0])


def test_transfer_self_refuses_mainnet_before_signing() -> None:
    chain = DevnetChain(Clock())
    chain.genesis = MAINNET_GENESIS
    signer = FakeSigner()

    with pytest.raises(SelftestRefusedError, match="mainnet"):
        run_transfer_self(signer, chain)
    assert signer.contexts == []
