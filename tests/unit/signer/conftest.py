from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from solders.keypair import Keypair

from taos.config.signer_schema import SignerConfig
from taos.signer.key import WalletKey
from taos.signer.ledger import SignerLedger
from taos.signer.service import SignerService
from tests.unit.signer import txbuild

NOW = datetime(2026, 11, 11, 10, 0, tzinfo=UTC)
ServiceFactory = Callable[..., SignerService]


@pytest.fixture
def keypair() -> Keypair:
    return txbuild.new_wallet()


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "signer.db"


@pytest.fixture
def make_service(keypair: Keypair, db_path: Path) -> Iterator[ServiceFactory]:
    ledgers: list[SignerLedger] = []

    def factory(
        config: SignerConfig | None = None,
        now: datetime = NOW,
        quotes: txbuild.FakeQuotes | None = None,
        tables: txbuild.FakeTables | None = None,
    ) -> SignerService:
        ledger = SignerLedger(db_path)
        ledgers.append(ledger)
        return SignerService(
            WalletKey(keypair),
            config or txbuild.signer_config(),
            ledger,
            quotes=quotes or txbuild.FakeQuotes(),
            tables=tables or txbuild.FakeTables(),
            clock=lambda: now,
        )

    yield factory
    for ledger in ledgers:
        ledger.close()
