"""Review U4/U5 L3: kunci venue tidak di-set dari web saat profil live/live_micro.

Nilai rahasia tidak pernah disimpan di state.db untuk ditunda, jadi `secret-set` kunci venue di
live ditolak (`venue_key_live_cli_only`): operator memakai CLI/shell. Unset tetap boleh
(pencabutan darurat), dan kunci non-venue tetap bisa di-set.
"""

import pytest
from dotenv import dotenv_values

from taos.settings.secretfmt import VENUE_SECRETS
from tests.integration.settings.rig import BINANCE_KEY, PAPER, PROFILE, daemon

NEW_KEY = "VENUEnew" + "K8" * 28


def test_venue_secret_names_cover_every_venue_key() -> None:
    assert {"BINANCE_API_KEY", "BINANCE_API_SECRET", "HYPERLIQUID_ACCOUNT_ADDRESS",
            "HYPERLIQUID_API_WALLET_KEY", "SOLANA_RPC_URL"} == VENUE_SECRETS  # fmt: skip


@pytest.mark.parametrize("name", ["BINANCE_API_KEY", "BINANCE_API_SECRET"])
def test_setting_a_venue_key_in_live_micro_is_cli_only(name: str) -> None:
    with daemon() as d:
        before = d.paths.env.read_bytes()
        reply = d.act("secret-set", {"confirm": PROFILE, "name": name, "value": NEW_KEY})

        assert (reply["status"], reply["result_code"]) == ("refused", "venue_key_live_cli_only")
        assert "CLI" in reply["message"]
        assert NEW_KEY not in str(reply)
        assert d.paths.env.read_bytes() == before


def test_other_secrets_and_unset_still_work_in_live_micro() -> None:
    with daemon() as d:
        token = "ghp_" + "a" * 36
        set_ = d.act("secret-set", {"confirm": PROFILE, "name": "GITHUB_TOKEN", "value": token})
        unset = d.act("secret-unset", {"confirm": PROFILE, "name": "BINANCE_API_KEY"})

        assert set_["result_code"] == "secret_set"
        assert unset["result_code"] == "secret_unset"  # pencabutan darurat tetap dari web
        assert "BINANCE_API_KEY" not in dotenv_values(d.paths.env)


def test_venue_keys_can_be_set_from_the_web_in_paper() -> None:
    with daemon(PAPER) as d:
        reply = d.act("secret-set", {"confirm": PROFILE, "name": "BINANCE_API_KEY",
                                     "value": NEW_KEY})  # fmt: skip
        assert reply["result_code"] == "secret_set"
        assert dotenv_values(d.paths.env)["BINANCE_API_KEY"] == NEW_KEY
        assert BINANCE_KEY not in d.paths.env.read_text()
