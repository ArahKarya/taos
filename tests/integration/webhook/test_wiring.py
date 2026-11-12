"""Perakitan webhook di `taos run` dan validasi config-nya (B54)."""

import socket
from contextlib import ExitStack

import pytest

from taos.config.automation_schema import WebhookConfig
from taos.config.profile import init_profile
from taos.config.schema import TaosConfig
from taos.config.secrets import required_secrets
from taos.webhook.wiring import serve_webhook

GOOD_SECRET = "0123456789abcdefghijklmnopqrstuv"  # 32 karakter, 32 berbeda


def _config(**webhook: object) -> TaosConfig:
    return TaosConfig.model_validate({"webhook": {"enabled": True, "port": _free_port(),
                                                  **webhook}})  # fmt: skip


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_webhook_is_off_by_default() -> None:
    paths = init_profile("p").paths
    out: list[str] = []
    with ExitStack() as stack:
        server = serve_webhook(paths, TaosConfig(), stack, scheduler=None, desk=None,
                               write=out.append)  # fmt: skip

    assert server is None
    assert out == []
    assert TaosConfig().webhook.enabled is False
    assert "WEBHOOK_SECRET" not in required_secrets(TaosConfig())


@pytest.mark.parametrize("env", ["", "WEBHOOK_SECRET=short\n", "WEBHOOK_SECRET=" + "z" * 64 + "\n"])
def test_missing_or_weak_secret_keeps_it_off(env: str) -> None:
    paths = init_profile("p").paths
    paths.env.write_text(env, encoding="utf-8")
    out: list[str] = []
    with ExitStack() as stack:
        server = serve_webhook(paths, _config(), stack, scheduler=None, desk=None,
                               write=out.append)  # fmt: skip

    assert server is None
    assert "Webhook off" in out[0]
    assert "openssl rand -hex 32" in out[0]
    assert "short" not in out[0]
    assert "z" * 64 not in out[0]


def test_enabled_webhook_listens_on_loopback_and_stops_with_the_stack() -> None:
    paths = init_profile("p").paths
    paths.env.write_text(f"WEBHOOK_SECRET={GOOD_SECRET}\n", encoding="utf-8")
    config = _config()
    out: list[str] = []
    with ExitStack() as stack:
        server = serve_webhook(paths, config, stack, scheduler=None, desk=None, write=out.append)
        assert server is not None
        assert server.server_address[0] == "127.0.0.1"
        with socket.create_connection(("127.0.0.1", config.webhook.port), timeout=2):
            pass
    assert "can never place orders" in out[0]
    assert GOOD_SECRET not in "".join(out)
    assert "WEBHOOK_SECRET" in required_secrets(config)


@pytest.mark.parametrize("bind", ["0.0.0.0", "192.168.1.5", "::", "8.8.8.8", "localhost"])  # noqa: S104
def test_bind_outside_loopback_or_tailscale_is_refused(bind: str) -> None:
    with pytest.raises(ValueError, match=r"webhook\.bind"):
        WebhookConfig(bind=bind)


def test_tailscale_bind_is_allowed() -> None:
    assert WebhookConfig(bind="100.101.102.103").bind == "100.101.102.103"


def test_defaults_keep_a_leaked_secret_cheap() -> None:
    settings = WebhookConfig()
    assert settings.global_per_minute == 6
    assert settings.max_wakes_per_day == 10
    assert settings.max_pipeline_runs_per_day == 4
