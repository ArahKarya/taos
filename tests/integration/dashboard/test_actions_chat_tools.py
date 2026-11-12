"""U3 review M2: chat web tidak mewarisi toolset `trade`/delegate/skill dari desk Telegram."""

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from taos.config.loader import ConfigError, load_config
from taos.config.schema import TaosConfig
from taos.webactions.chat import ChatActions, WebChannel, web_toolsets
from taos.webactions.service import Refused
from tests.integration.dashboard.actions_env import CONFIG, Rig, key, rig

TRADE_DESK = CONFIG + (
    "gateway:\n  telegram:\n"
    "    toolsets: [market, account, journal, memory, skill, delegate, trade]\n"
)


def _config(extra: str) -> TaosConfig:
    return TaosConfig.model_validate(
        {
            "gateway": {
                "telegram": {"toolsets": ["market", "journal", "skill", "delegate", "trade"]}
            },
            "dashboard": json.loads(extra),
        }
    )


def test_web_toolsets_default_drops_trade_delegate_skill() -> None:
    assert web_toolsets(_config("{}")) == ("market", "journal")


def test_trade_only_with_explicit_opt_in_and_only_if_telegram_has_it() -> None:
    allowed = _config('{"chat_allow_trade": true, "chat_toolsets": ["market", "trade"]}')
    no_telegram = TaosConfig.model_validate(
        {"dashboard": {"chat_allow_trade": True, "chat_toolsets": ["market", "trade"]}}
    )

    assert web_toolsets(allowed) == ("market", "trade")
    assert web_toolsets(no_telegram) == ("market",)  # web tidak melebihi chat Telegram


@pytest.mark.parametrize(
    "dashboard", ['{"chat_toolsets": ["trade"]}', '{"chat_toolsets": ["delegate"]}',
                  '{"chat_toolsets": ["skill"]}'],
)  # fmt: skip
def test_config_refuses_dangerous_web_toolsets(dashboard: str) -> None:
    with pytest.raises(ValueError, match="chat_toolsets"):
        _config(dashboard)


def test_executor_refuses_trade_tools_without_opt_in(tmp_path: Path) -> None:
    desk = object()
    chat = ChatActions(WebChannel(tmp_path / "state.db"), desk, toolsets=("market", "trade"))  # pyright: ignore[reportArgumentType]

    with pytest.raises(Refused) as caught:
        chat.chat_new({}, object())  # pyright: ignore[reportArgumentType]
    assert caught.value.result_code == "chat_trade_tools_disabled"


def _web_session_toolsets(r: Rig) -> list[str]:
    turn = r.post("chat", {"idempotency_key": key(1), "text": "ping"}).json()["data"]
    found = r.get(f"chat/turns/{turn['result']['turn_id']}", wait="10").json()["data"]
    deadline = time.monotonic() + 5
    while found["session_id"] is None and time.monotonic() < deadline:
        time.sleep(0.05)
    with closing(sqlite3.connect(r.paths.state_db)) as conn:
        row = conn.execute(
            "SELECT toolsets_json FROM sessions WHERE id = ?", (found["session_id"],)
        ).fetchone()
    return list(json.loads(row[0]))


def test_web_chat_session_has_no_trade_tools_even_if_telegram_desk_does() -> None:
    with rig(TRADE_DESK) as r:
        toolsets = _web_session_toolsets(r)

    assert "trade" not in toolsets
    assert "delegate" not in toolsets
    assert "skill" not in toolsets
    assert toolsets == ["market", "account", "journal", "memory"]


def test_sabotage_without_web_factory_web_chat_would_get_trade() -> None:
    """Bukti test di atas bermakna: desk tanpa `factory_for` web memberi toolset Telegram."""
    with rig(TRADE_DESK, web_desk=False) as r:
        assert "trade" in _web_session_toolsets(r)


def test_config_file_with_trade_and_no_opt_in_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("dashboard:\n  chat_toolsets: [market, trade]\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="chat_allow_trade"):
        load_config(path)
