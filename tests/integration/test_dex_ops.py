"""Review #130 M2: operator melihat dan menyelesaikan swap yang macet (`taos dex`)."""

from decimal import Decimal

import pytest
from typer.testing import CliRunner, Result

from taos import operator
from taos.cli import app
from taos.config.profile import init_profile, profile_paths
from taos.dex_ops import DexOpsError, list_swaps, resolve_swap, token_account_check
from taos.journal import db
from taos.runtime import profile_lock
from taos.venues.solana_swaps import SwapFee, SwapFill, SwapOrder, SwapStore
from tests.acceptance.test_s8_dex import REGISTRY, RISK
from tests.integration.venues.solana_live_fakes import (
    LAST_VALID,
    T0,
    USDC_MINT,
    WALLET,
    Clock,
    Effect,
    FakeChain,
    sig,
)
from tests.unit.marketdata.jupiter_fake import SOL_MINT

D = Decimal
PROFILE = "dx"


@pytest.fixture
def chain() -> FakeChain:
    paths = init_profile(PROFILE).paths
    paths.config.write_text(
        "mode: live_micro\nequity_allocation: 1000\nbase_currency: USDC\nvenues:\n  jup:\n"
        f"    type: solana\n    chain: solana\n    quote_notional: 400\n{REGISTRY}{RISK}",
        encoding="utf-8",
    )
    clock = Clock()
    connection = db.open_database(paths.trades_db, "trades")
    store = SwapStore(connection, "jup", clock=clock)
    order = SwapOrder("c1", "SOL/USDC", "buy", D("0.1"), USDC_MINT, SOL_MINT, 8_330_000, 1)
    store.insert_pending(
        order, signature=sig(1), blockhash="bh", last_valid_block_height=LAST_VALID
    )
    connection.close()
    return FakeChain(clock)


def _status(client_order_id: str = "c1") -> str:
    paths = profile_paths(PROFILE)
    connection = db.open_database(paths.trades_db, "trades")
    try:
        row = SwapStore(connection, "jup", clock=Clock()).get(client_order_id)
        assert row is not None
        return f"{row.status}:{row.reason}"
    finally:
        connection.close()


def test_list_shows_pending_swaps(chain: FakeChain) -> None:
    (row,) = list_swaps(PROFILE)

    assert (row.client_order_id, row.status, row.signature) == ("c1", "pending", sig(1))


def test_resolve_needs_explicit_confirmation(chain: FakeChain) -> None:
    chain.height = LAST_VALID + 100

    with pytest.raises(DexOpsError, match="--yes"):
        resolve_swap(PROFILE, "c1", as_="failed", yes=False, rpc=chain)
    assert _status().startswith("pending")


def test_resolve_failed_only_when_it_can_no_longer_land(chain: FakeChain) -> None:
    with pytest.raises(DexOpsError, match="can still land"):  # blockhash masih berlaku
        resolve_swap(PROFILE, "c1", as_="failed", yes=True, rpc=chain)

    chain.height = LAST_VALID + 100
    note = resolve_swap(PROFILE, "c1", as_="failed", yes=True, rpc=chain)

    assert "not found on-chain" in note
    assert _status().startswith("expired:operator resolve")


def test_resolve_failed_is_refused_when_it_landed(chain: FakeChain) -> None:
    chain.land(sig(1), Effect(100_000_000, -8_330_000))

    with pytest.raises(DexOpsError, match="landed"):
        resolve_swap(PROFILE, "c1", as_="failed", yes=True, rpc=chain)


def test_resolve_confirmed_needs_a_landed_swap_and_operator_amounts(chain: FakeChain) -> None:
    with pytest.raises(DexOpsError, match="not found on-chain"):
        resolve_swap(PROFILE, "c1", as_="confirmed", yes=True, rpc=chain,
                     filled_qty=D("0.1"), price=D("83.3"))  # fmt: skip
    chain.land(sig(1), Effect(100_000_000, -8_330_000))
    with pytest.raises(DexOpsError, match="--filled-qty"):
        resolve_swap(PROFILE, "c1", as_="confirmed", yes=True, rpc=chain)
    with pytest.raises(DexOpsError, match="signature"):
        resolve_swap(PROFILE, "c1", as_="confirmed", yes=True, rpc=chain, signature="other",
                     filled_qty=D("0.1"), price=D("83.3"))  # fmt: skip

    resolve_swap(PROFILE, "c1", as_="confirmed", yes=True, rpc=chain, signature=sig(1),
                 filled_qty=D("0.1"), price=D("83.3"))  # fmt: skip

    assert _status().startswith("confirmed:operator resolve")


@pytest.mark.parametrize(
    "outcome",
    [
        operator.PanicOutcome(None, remaining_positions=1),  # langsung
        operator.PanicOutcome(None, remaining_positions=1, via_daemon=True),  # daemon
        operator.PanicOutcome(4242),  # didelegasikan: hasil belum terlihat
        operator.PanicOutcome(4242, unconfirmed="no answer"),
    ],
)
def test_panic_prints_the_manual_dex_hint_on_every_branch(
    chain: FakeChain, monkeypatch: pytest.MonkeyPatch, outcome: operator.PanicOutcome
) -> None:
    monkeypatch.setattr(operator, "panic", lambda _p, _v: outcome)

    result = CliRunner().invoke(app, ["panic", "--profile", PROFILE, "--yes"])

    assert "close them manually" in result.output


def test_kill_prints_the_manual_dex_hint(chain: FakeChain, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator, "kill", lambda _p, _v: operator.KillOutcome(via_daemon=True))

    result = CliRunner().invoke(app, ["kill", "--profile", PROFILE])

    assert result.exit_code == 0
    assert "close them manually" in result.output


def test_cli_lists_and_refuses_without_yes(chain: FakeChain) -> None:
    runner = CliRunner()

    listed = runner.invoke(app, ["dex", "swaps", "--profile", PROFILE])
    refused = runner.invoke(app, ["dex", "resolve", "c1", "--profile", PROFILE, "--as", "failed"])

    assert listed.exit_code == 0
    assert "c1" in listed.output
    assert "pending" in listed.output
    assert refused.exit_code == 1
    assert "--yes" in refused.output


def test_cli_lists_unbooked_failed_fees_and_suspect_fills(chain: FakeChain) -> None:
    paths = profile_paths(PROFILE)
    connection = db.open_database(paths.trades_db, "trades")
    store = SwapStore(connection, "jup", clock=Clock())
    pending = store.get("c1")
    assert pending is not None
    store.finish(pending, "failed", reason="failed on-chain", fee=SwapFee(D("0.000025"), "SOL"))
    order = SwapOrder("c2", "SOL/USDC", "buy", D("0.1"), USDC_MINT, SOL_MINT, 8_330_000, 1)
    row = store.insert_pending(order, signature=sig(2), blockhash="bh", last_valid_block_height=9)
    filled = store.finish(row, "confirmed", fill=SwapFill(D("0.1"), D(83), D(0), "SOL", 501))
    store.mark_finality(filled, "suspect", "not found at finalized")
    connection.close()

    listed = CliRunner().invoke(app, ["dex", "swaps", "--profile", PROFILE])

    assert listed.exit_code == 0
    assert "burned by failed swaps (booked in journal PnL by `taos run`, B56): 0.000025 SOL" in (
        listed.output
    )
    assert "[SUSPECT at finalized]" in listed.output


def test_resolve_failed_records_the_fee_when_it_landed_with_an_error(chain: FakeChain) -> None:
    chain.land(sig(1), Effect(0, 0, err={"InstructionError": [3, {"Custom": 6001}]}))

    note = resolve_swap(PROFILE, "c1", as_="failed", yes=True, rpc=chain)

    assert "err=" in note
    paths = profile_paths(PROFILE)
    connection = db.open_database(paths.trades_db, "trades")
    try:
        row = SwapStore(connection, "jup", clock=Clock()).get("c1")
    finally:
        connection.close()
    assert row is not None
    assert row.status == "failed"
    assert row.failed_fee == SwapFee(D("0.000025000"), "SOL")
    assert row.fee_lamports == 25_000  # dari meta; dibukukan OMS saat taos run berikutnya (B56)


def test_status_shows_unbooked_failed_swap_fees(chain: FakeChain) -> None:
    paths = profile_paths(PROFILE)
    connection = db.open_database(paths.trades_db, "trades")
    store = SwapStore(connection, "jup", clock=Clock())
    pending = store.get("c1")
    assert pending is not None
    store.finish(pending, "failed", reason="failed on-chain", fee=SwapFee(D("0.000025"), "SOL"))
    connection.close()

    result = CliRunner().invoke(app, ["status", "--profile", PROFILE])

    assert result.exit_code == 0, result.output
    assert "jup: fees of failed swaps not booked in PnL: 0.000025 SOL" in result.output


def test_dex_swaps_warns_about_token_accounts_outside_the_ata(chain: FakeChain) -> None:
    assert token_account_check(PROFILE, rpc=chain, wallet=WALLET) == ()
    chain.extra_units[USDC_MINT] = 5_000_000

    warnings = token_account_check(PROFILE, rpc=chain, wallet=WALLET)

    assert len(warnings) == 1
    assert "USDC" in warnings[0]


def _fail_c1(fee: SwapFee | None) -> None:
    paths = profile_paths(PROFILE)
    connection = db.open_database(paths.trades_db, "trades")
    store = SwapStore(connection, "jup", clock=Clock())
    pending = store.get("c1")
    assert pending is not None
    lamports = None if fee is None else 25_000
    store.finish(pending, "failed", reason="failed on-chain", fee=fee, fee_lamports=lamports)
    connection.close()


def test_status_hides_fees_the_oms_already_booked(chain: FakeChain) -> None:
    _fail_c1(SwapFee(D("0.000025"), "SOL"))
    connection = db.open_database(profile_paths(PROFILE).trades_db, "trades")
    connection.execute(
        "INSERT INTO tx_fees (venue, tx_id, symbol, native_units, native_asset, amount, at,"
        " recorded_at, booked_at) VALUES ('jup', ?, 'SOL/USDC', '25000', 'SOL', '0.002', 't',"
        " 't', 't')",
        (sig(1),),
    )
    connection.close()

    result = CliRunner().invoke(app, ["status", "--profile", PROFILE])

    assert result.exit_code == 0, result.output
    assert "not booked" not in result.output


def test_status_counts_failed_swap_fees_not_read_yet(chain: FakeChain) -> None:
    _fail_c1(None)

    result = CliRunner().invoke(app, ["status", "--profile", PROFILE])

    assert result.exit_code == 0, result.output
    assert "jup: 1 failed swap fee(s) not read yet" in result.output


def test_unread_counter_ignores_failed_swaps_from_before_the_migration(chain: FakeChain) -> None:
    """M4: baris fee_tracked = 0 tidak pernah dilaporkan, jadi tidak menahan order."""
    _fail_c1(None)
    connection = db.open_database(profile_paths(PROFILE).trades_db, "trades")
    connection.execute("UPDATE solana_swaps SET fee_tracked = 0")
    connection.close()

    result = CliRunner().invoke(app, ["status", "--profile", PROFILE])

    assert result.exit_code == 0, result.output
    assert "not read yet" not in result.output


def test_resolve_never_stores_an_implausible_fee(chain: FakeChain) -> None:
    chain.land(sig(1), Effect(0, 0, err={"InstructionError": [3, {"Custom": 6001}]}))
    meta = chain.landed[sig(1)]["meta"]
    assert isinstance(meta, dict)
    meta["fee"] = -5  # type: ignore[index]

    resolve_swap(PROFILE, "c1", as_="failed", yes=True, rpc=chain)

    assert _status().startswith("failed")
    connection = db.open_database(profile_paths(PROFILE).trades_db, "trades")
    try:
        row = SwapStore(connection, "jup", clock=Clock()).get("c1")
    finally:
        connection.close()
    assert row is not None
    assert row.fee_lamports is None


def _pending_fee(*, tracked: bool = True) -> None:
    _fail_c1(None)
    connection = db.open_database(profile_paths(PROFILE).trades_db, "trades")
    connection.execute(
        "INSERT INTO tx_fees (venue, tx_id, symbol, native_units, native_asset, amount, at,"
        " recorded_at) VALUES ('jup', ?, 'SOL/USDC', NULL, 'SOL', NULL, ?, ?)",
        (sig(1), T0.isoformat(), T0.isoformat()),
    )
    if not tracked:
        connection.execute("UPDATE solana_swaps SET fee_tracked = 0")
    connection.close()


def _waive(*extra: str) -> Result:
    return CliRunner().invoke(app, ["dex", "waive-fee", sig(1), "--profile", PROFILE, *extra])


def _fee_rows() -> tuple[tuple[object, ...] | None, list[tuple[object, ...]]]:
    connection = db.open_database(profile_paths(PROFILE).trades_db, "trades")
    try:
        fee = connection.execute(
            "SELECT amount, native_units, booked_at FROM tx_fees WHERE booked_at IS NOT NULL"
        ).fetchone()
        audit = connection.execute("SELECT actor, reason FROM tx_fee_waivers").fetchall()
    finally:
        connection.close()
    return fee, audit


def test_operator_waives_a_pending_fee_once_with_an_audit_trail(chain: FakeChain) -> None:
    _pending_fee()

    first = _waive("--reason", "RPC pruned the history")
    again = _waive("--reason", "RPC pruned the history")

    assert first.exit_code == 0, first.output
    assert "waived" in first.output
    assert again.exit_code == 0, again.output
    assert "already waived" in again.output
    fee, audit = _fee_rows()
    assert fee is not None
    assert fee[:2] == ("0", "0")
    assert len(audit) == 1
    assert str(audit[0][0]).startswith("operator:cli")
    assert audit[0][1] == "RPC pruned the history"


@pytest.mark.parametrize("case", ["no-reason", "untracked", "not-pending"])
def test_waive_fee_refuses_without_writing(chain: FakeChain, case: str) -> None:
    if case == "not-pending":
        _fail_c1(None)
    else:
        _pending_fee(tracked=case != "untracked")

    result = _waive() if case == "no-reason" else _waive("--reason", "x")

    assert result.exit_code != 0
    assert _fee_rows() == (None, [])


def test_waive_fee_needs_taos_run_stopped(chain: FakeChain) -> None:
    _pending_fee()

    with profile_lock(profile_paths(PROFILE)):
        result = _waive("--reason", "x")

    assert result.exit_code != 0
    assert "stop `taos run`" in result.output
