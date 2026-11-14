"""U3 (B60): `taos run` menawarkan aksi web di socket UI HANYA bila config daemon mengizinkan."""

from collections.abc import Iterator
from contextlib import ExitStack

import pytest

from taos.config.loader import load_config
from taos.rpc.client import call
from taos.rpc.server import ui_socket_path
from taos.run import _serve_web  # pyright: ignore[reportPrivateUsage]
from taos.runtime import build_paper_runtime
from taos.webactions.wiring import WebParts
from tests.integration.dashboard.actions_env import CONFIG, _profile, short_home  # pyright: ignore[reportPrivateUsage]
from tests.integration.test_operator import FakeSource

PLAIN = "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"


@pytest.fixture(autouse=True)
def _home() -> Iterator[None]:
    with short_home():
        yield


@pytest.mark.parametrize(("config", "offered"), [(CONFIG, True), (PLAIN, False)])
def test_web_actions_follow_daemon_config(config: str, offered: bool) -> None:
    paths = _profile(config)
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    lines: list[str] = []
    try:
        with ExitStack() as stack:
            _serve_web(paths, load_config(paths.config), runtime, stack, lines.append,
                       parts=WebParts())  # fmt: skip
            hello = call(ui_socket_path(paths), "ui.hello")
    finally:
        runtime.close()

    assert ("ui.action" in hello["methods"]) is offered
    assert {"market", "candles", "activity", "ui.hello"} <= set(hello["methods"])
    assert any("Web actions on" in line for line in lines) is offered
    if offered:
        assert hello["chat"] == {"available": False, "reason": "chat_unavailable"}
