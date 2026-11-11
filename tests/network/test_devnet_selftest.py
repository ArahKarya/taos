"""B45: jalur signer -> kirim -> konfirmasi di Solana devnet SUNGGUHAN (manual, opsional).

Dilewati secara default (`-m "not network"` di pyproject). Menjalankan:

    TAOS_DEVNET_PROFILE=<profil> uv run pytest -m network tests/network

Syarat: `taos signer --profile <profil>` sudah berjalan dengan wallet devnet yang punya sedikit
SOL devnet (gratis dari faucet devnet; tidak ada deposit dana sungguhan).
"""

import os

import pytest

from taos.live_solana import selftest_profile

pytestmark = pytest.mark.network


def test_transfer_self_on_devnet() -> None:
    profile = os.environ.get("TAOS_DEVNET_PROFILE")
    if not profile:
        pytest.skip("set TAOS_DEVNET_PROFILE to a profile whose `taos signer` is running")

    report = selftest_profile(profile, lamports=1000)

    assert report.cluster == "devnet"
    assert report.ok, report
