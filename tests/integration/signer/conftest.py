import pytest
from solders.keypair import Keypair


@pytest.fixture
def keypair() -> Keypair:
    return Keypair()
