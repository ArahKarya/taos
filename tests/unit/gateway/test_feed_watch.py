"""FR-MD-03: harga basi > stale_alert_after_s → satu notice, lalu satu notice pulih, per simbol."""

from datetime import UTC, datetime, timedelta

from taos.gateway.feed_watch import PriceFeedWatch

T0 = datetime(2026, 11, 11, 8, 0, tzinfo=UTC)
AFTER = timedelta(seconds=120)


class Stale:
    def __init__(self) -> None:
        self.symbols: tuple[str, ...] = ()

    def __call__(self) -> tuple[str, ...]:
        return self.symbols


def test_one_notice_per_symbol_per_episode_and_one_recovery() -> None:
    stale = Stale()
    watch = PriceFeedWatch(stale, alert_after=AFTER, started=T0)
    now = T0 + timedelta(minutes=5)

    stale.symbols = ("BTC/USDT",)
    first = watch.check(now)
    again = watch.check(now + timedelta(seconds=2))
    stale.symbols = ("BTC/USDT", "ETH/USDT")
    second = watch.check(now + timedelta(seconds=4))
    stale.symbols = ("ETH/USDT",)
    recovered = watch.check(now + timedelta(seconds=6))

    assert [n.level for n in first] == ["errors"]
    assert "BTC/USDT" in first[0].text
    assert "120 s" in first[0].text
    assert again == []
    assert len(second) == 1
    assert "ETH/USDT" in second[0].text
    assert len(recovered) == 1
    assert "BTC/USDT" in recovered[0].text
    assert "fresh again" in recovered[0].text
    assert recovered[0].level == "errors"


def test_startup_grace_suppresses_alerts() -> None:
    stale = Stale()
    stale.symbols = ("BTC/USDT",)
    watch = PriceFeedWatch(stale, alert_after=AFTER, started=T0)

    assert watch.check(T0 + timedelta(seconds=30)) == []
    assert len(watch.check(T0 + timedelta(seconds=121))) == 1


def test_restore_replays_an_uncommitted_episode() -> None:
    stale = Stale()
    watch = PriceFeedWatch(stale, alert_after=AFTER, started=T0)
    now = T0 + timedelta(minutes=5)
    stale.symbols = ("BTC/USDT",)
    saved = watch.snapshot()

    assert len(watch.check(now)) == 1
    watch.restore(saved)  # commit gagal: notice yang sama harus muncul lagi
    assert len(watch.check(now)) == 1
