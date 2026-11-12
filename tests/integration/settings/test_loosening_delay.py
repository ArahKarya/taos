"""U4a (B61) sabotase: delay pelonggaran di live_micro tidak bisa dilewati.

Coba: banyak perubahan kecil berulang, restart (daemon baru), replay idempotensi, dan path yang
sama berulang kali. Berkas `config.yaml` (yang dimuat restart) tidak pernah melonggar sebelum
1800 s berlalu sejak perubahan TERAKHIR path itu.
"""

from decimal import Decimal

from taos.config.loader import load_config
from taos.settings.fields import LOOSEN_DELAY_S
from taos.settings.store import SettingsStore
from taos.webactions.settings import SettingsActions
from tests.integration.settings.rig import Daemon, daemon


def _max_order(d: Daemon) -> Decimal:
    return load_config(d.paths.config).risk.max_order_pct


def test_small_repeated_loosenings_never_shorten_the_wait() -> None:
    with daemon() as d:
        for step in range(1, 11):  # 2.1, 2.2, ... 3.0 tiap 5 menit = 45 menit total
            reply = d.apply(("risk.max_order_pct", f"{2 + step / 10:.1f}"))
            assert reply["result_code"] == "staged"
            d.clock.advance(minutes=5)
            assert d.settings.apply_due() == 0
            assert _max_order(d) == Decimal(2)  # berkas tetap ketat

        d.clock.advance(seconds=LOOSEN_DELAY_S - 5 * 60 - 1)  # 1 s sebelum tempo terakhir
        assert d.settings.apply_due() == 0
        assert _max_order(d) == Decimal(2)
        d.clock.advance(seconds=1)
        assert d.settings.apply_due() == 1
        assert _max_order(d) == Decimal(3)  # target absolut terakhir, tidak berlipat


def test_restart_or_a_fresh_daemon_never_activates_a_staged_change() -> None:
    with daemon() as d:
        d.apply(("risk.daily_loss_pct", "5"))
        d.clock.advance(minutes=29)
        fresh = SettingsActions(d.paths, SettingsStore(d.paths.state_db, clock=d.clock),
                                clock=d.clock)  # fmt: skip
        assert fresh.apply_due() == 0
        assert load_config(d.paths.config).risk.daily_loss_pct == Decimal(3)


def test_idempotent_replay_does_not_stage_or_apply_again() -> None:
    with daemon() as d:
        body = {"confirm": "demo", "base_hash": d.base(),
                "changes": [{"path": "risk.daily_loss_pct", "value": "5"}]}  # fmt: skip
        ident = {"login": "alice@example.com", "tags": []}
        params = {"action": "settings-apply", "identity": ident, "peer": "100.64.0.9",
                  "body": {"idempotency_key": "same-key-0000000001", **body}}  # fmt: skip
        first = d.service.action(params)
        d.clock.advance(minutes=20)
        again = d.service.action(params)

        assert again["replayed"] is True
        assert again["action_id"] == first["action_id"]
        d.clock.advance(minutes=10, seconds=1)  # 30 menit sejak yang PERTAMA
        assert d.settings.apply_due() == 1


def test_every_risk_and_budget_loosening_is_staged_however_small() -> None:
    with daemon() as d:
        for path, value in (("risk.max_order_pct", "2.0001"), ("risk.require_stop_loss", False),
                            ("risk.max_orders_per_day", 101), ("risk.min_stop_atr_mult", "0.49"),
                            ("llm.research_budget_usd", "20.01"), ("equity_allocation", "301"),
                            ("pipeline.live_budget_share", "0.51")):  # fmt: skip
            reply = d.apply((path, value))
            assert reply["result_code"] == "staged", path
        assert d.settings.apply_due() == 0
        config = load_config(d.paths.config)
        assert config.risk.require_stop_loss is True
        assert config.equity_allocation == Decimal(300)
