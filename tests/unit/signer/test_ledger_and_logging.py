"""Log keputusan: batas baris penolakan (M3) dan nilai rusak fail-closed (L3)."""

import sqlite3
from pathlib import Path

import pytest
from solders.keypair import Keypair

from taos.signer.ledger import LedgerCorruptError, SignerLedger
from tests.unit.signer import txbuild as tb
from tests.unit.signer.conftest import NOW, ServiceFactory
from tests.unit.signer.test_policy import _sign


def test_rejection_rows_are_capped_per_minute(make_service: ServiceFactory, db_path: Path) -> None:
    service = make_service(tb.signer_config(max_logged_rejections_per_minute=3))
    for _ in range(10):
        assert set(service.handle_line(b"garbage\n")) == {"rejected"}

    ledger = SignerLedger(db_path)
    assert len(ledger.rows()) == 3
    assert ledger.suppressed_rejections() == 7
    ledger.close()


def test_signed_rows_are_never_suppressed(
    make_service: ServiceFactory, keypair: Keypair, db_path: Path
) -> None:
    service = make_service(tb.signer_config(max_logged_rejections_per_minute=1))
    for _ in range(3):
        service.handle_line(b"garbage\n")
    w = keypair.pubkey()
    tx = tb.encode_v0(w, [tb.sol_transfer(w, w, 5)])
    assert "signed_tx" in _sign(service, tx, tb.self_context(5))

    ledger = SignerLedger(db_path)
    assert [r["decision"] for r in ledger.rows()] == ["rejected", "signed"]
    ledger.close()


def _insert(db_path: Path, amount: str | None) -> None:
    SignerLedger(db_path).close()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO signer_decisions (decided_at, utc_day, input_mint, in_amount, decision,"
            " reason) VALUES (?, ?, ?, ?, 'signed', 'x')",
            (NOW.isoformat(), NOW.date().isoformat(), str(tb.WSOL), amount),
        )


@pytest.mark.parametrize("value", ["-100", "NaN", "Infinity", "abc", None, "sNaN"])
def test_corrupt_signed_amount_fails_closed(db_path: Path, value: str | None) -> None:
    _insert(db_path, value)
    ledger = SignerLedger(db_path)

    with pytest.raises(LedgerCorruptError):
        ledger.signed_on(str(tb.WSOL), NOW.date().isoformat())
    ledger.close()


def test_corrupt_ledger_rejects_signing(
    make_service: ServiceFactory, keypair: Keypair, db_path: Path
) -> None:
    _insert(db_path, "-100")
    w = keypair.pubkey()

    reply = _sign(make_service(), tb.encode_v0(w, [tb.sol_transfer(w, w, 5)]), tb.self_context(5))

    assert set(reply) == {"rejected"}
