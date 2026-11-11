"""Dead-man heartbeat (FR-SCH-06): ping hanya selama loop trading sehat, tidak pernah crash."""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from taos.config.schema import HeartbeatConfig, TaosConfig
from taos.heartbeat import HealthSignals, Heartbeat, health_problems, resolve_url

T0 = datetime(2026, 11, 11, 8, 0, tzinfo=UTC)
URL = "https://hc.example.org/ping/s3cr3t-token-123"


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class Signals:
    """Sinyal kesehatan yang bisa diubah test."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.stale: tuple[str, ...] = ()
        self.guardian_ok = True
        self.recon: str | None = "ok"

    def build(self) -> HealthSignals:
        return HealthSignals(
            stale_symbols=lambda: self.stale,
            guardian_tick=lambda: self.clock.now if self.guardian_ok else T0,
            reconciliation=lambda: None if self.recon is None else (self.recon, self.clock.now),
        )


def _recorder(status: int = 200) -> tuple[list[httpx.Request], httpx.Client]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)

    return seen, httpx.Client(transport=httpx.MockTransport(handler))


def _beat(signals: Signals, client: httpx.Client, clock: Clock) -> Heartbeat:
    return Heartbeat(URL, signals.build(), interval_s=60, timeout_s=5, client=client, clock=clock)


def test_healthy_loops_ping_every_interval() -> None:
    clock = Clock()
    signals = Signals(clock)
    seen, client = _recorder()
    beat = _beat(signals, client, clock)

    assert beat.tick() is True
    clock.now += timedelta(seconds=30)
    assert beat.tick() is None  # belum waktunya
    clock.now += timedelta(seconds=31)
    assert beat.tick() is True

    assert [str(r.url) for r in seen] == [URL, URL]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("stale", "price feed stale"),
        ("guardian", "stop guardian"),
        ("recon_error", "reconciliation error"),
        ("recon_mismatch", "reconciliation mismatch"),
    ],
)
def test_unhealthy_loops_stop_the_ping_and_log_why_once(
    change: str, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    clock = Clock()
    signals = Signals(clock)
    seen, client = _recorder()
    beat = _beat(signals, client, clock)
    clock.now += timedelta(minutes=5)  # lewat masa tenggat startup
    if change == "stale":
        signals.stale = ("BTC/USDT",)
    elif change == "guardian":
        signals.guardian_ok = False
    else:
        signals.recon = change.removeprefix("recon_")

    with caplog.at_level(logging.WARNING, logger="taos.heartbeat"):
        assert beat.tick() is False
        clock.now += timedelta(seconds=61)
        assert beat.tick() is False

    assert seen == []
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1  # sekali per episode
    assert reason in warnings[0].getMessage()


def test_ping_resumes_when_healthy_again() -> None:
    clock = Clock()
    signals = Signals(clock)
    seen, client = _recorder()
    beat = _beat(signals, client, clock)
    signals.stale = ("BTC/USDT",)
    assert beat.tick() is False

    signals.stale = ()
    clock.now += timedelta(seconds=61)
    assert beat.tick() is True
    assert len(seen) == 1


def test_missing_reconciliation_is_only_unhealthy_after_the_startup_grace() -> None:
    clock = Clock()
    signals = Signals(clock)
    signals.recon = None
    built = signals.build()

    assert health_problems(built, now=T0, started=T0) == []
    later = T0 + timedelta(minutes=10)
    assert any("reconciliation" in p for p in health_problems(built, now=later, started=T0))


def test_guardian_that_never_ticked_is_unhealthy_after_grace() -> None:
    signals = HealthSignals(
        stale_symbols=lambda: (), guardian_tick=lambda: None, reconciliation=lambda: ("ok", T0)
    )

    assert health_problems(signals, now=T0, started=T0) == []
    problems = health_problems(signals, now=T0 + timedelta(seconds=30), started=T0)
    assert any("stop guardian" in p for p in problems)


@pytest.mark.parametrize("status", [500, 404])
def test_ping_failures_are_logged_once_per_episode_without_the_secret(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    clock = Clock()
    signals = Signals(clock)
    _seen, client = _recorder(status)
    beat = _beat(signals, client, clock)

    with caplog.at_level(logging.INFO, logger="taos.heartbeat"):
        for _ in range(3):
            assert beat.tick() is False
            clock.now += timedelta(seconds=61)

    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "hc.example.org" in caplog.text
    assert "s3cr3t" not in caplog.text


def test_network_errors_never_escape_and_recovery_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = Clock()
    signals = Signals(clock)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError(f"cannot reach {request.url}")
        return httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    beat = _beat(signals, client, clock)

    with caplog.at_level(logging.INFO, logger="taos.heartbeat"):
        assert beat.tick() is False
        clock.now += timedelta(seconds=61)
        assert beat.tick() is True

    assert "recovered" in caplog.text
    assert "s3cr3t" not in caplog.text


def test_broken_health_signal_counts_as_unhealthy_and_never_raises() -> None:
    clock = Clock()

    def boom() -> tuple[str, ...]:
        raise RuntimeError("feed gone")

    seen, client = _recorder()
    signals = HealthSignals(
        stale_symbols=boom, guardian_tick=lambda: T0, reconciliation=lambda: ("ok", T0)
    )
    beat = Heartbeat(URL, signals, interval_s=60, timeout_s=5, client=client, clock=clock)

    assert beat.tick() is False
    assert seen == []


# --- sumber URL --------------------------------------------------------------------------


def _env(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def test_env_url_wins_over_config(tmp_path: Path) -> None:
    config = TaosConfig(heartbeat=HeartbeatConfig(url="https://cfg.example.org/x"))
    env = _env(tmp_path, f"HEARTBEAT_URL={URL}\n")

    assert resolve_url(config, env) == URL


def test_config_url_used_without_env(tmp_path: Path) -> None:
    config = TaosConfig(heartbeat=HeartbeatConfig(url="https://cfg.example.org/x"))

    assert resolve_url(config, tmp_path / "missing.env") == "https://cfg.example.org/x"
    assert resolve_url(TaosConfig(), tmp_path / "missing.env") is None


def test_plain_http_env_url_is_refused(tmp_path: Path) -> None:
    env = _env(tmp_path, "HEARTBEAT_URL=http://hc.example.org/ping/abc\n")

    with pytest.raises(ValueError, match="https"):
        resolve_url(TaosConfig(), env)


def test_heartbeat_config_defaults() -> None:
    config = HeartbeatConfig()

    assert config.interval_s == 60
    assert config.timeout_s == 10
