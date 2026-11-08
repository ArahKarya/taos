"""Toolset `research` di registry, prompt, dan chat (#24): untrusted, hanya baca, tidak bercampur
dengan eksekusi order, dan hasilnya tidak pernah masuk prompt sistem."""

from datetime import date

import httpx
import pytest

from taos.chat import ChatError, _check_combination  # pyright: ignore[reportPrivateUsage]
from taos.config.schema import TaosConfig
from taos.prompt.builder import build_system_prompt, inputs_from_config
from taos.tools.builtin.research import register_research_tools
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolRegistry
from tests.integration.research.conftest import make_service
from tests.integration.research.test_channels import github


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    register_research_tools(registry, make_service(github))
    return registry


def test_every_channel_action_becomes_a_tool_with_its_schema() -> None:
    view = _registry().view(("research",))
    names = {spec.name for spec in view.specs()}

    assert {"research_catalog", "read_url", "github_search", "github_read", "github_releases",
            "github_commits", "web_read", "youtube_subtitles"} <= names  # fmt: skip
    assert "web_search" not in names  # mati secara default (PRD Q6)
    github_read = view.get("github_read")
    assert github_read is not None
    assert github_read.untrusted_output
    assert github_read.schema["required"] == ["target"]
    assert github_read.schema["additionalProperties"] is False


def test_no_research_tool_can_write_or_touch_credentials() -> None:
    names = {spec.name for spec in _registry().view(("research",)).specs()}
    forbidden = ("post", "comment", "like", "login", "send", "trade", "order", "config", "key")
    assert not [n for n in names for word in forbidden if word in n]


def test_tool_result_is_wrapped_as_untrusted() -> None:
    dispatcher = Dispatcher(_registry().view(("research",)))

    from taos.llm.types import ToolCall  # noqa: PLC0415

    result = dispatcher.dispatch(
        ToolCall("c1", "read_url", {"url": "https://github.com/bitcoin/bitcoin"})
    )

    assert '"untrusted": true' in result.content
    assert "bitcoin/bitcoin" in result.content


@pytest.mark.parametrize("private", ["trade", "account", "journal"])
def test_research_cannot_share_a_session_with_private_state(private: str) -> None:
    # Saldo, posisi, dan riwayat trade bisa dibocorkan lewat URL riset (review #52).
    with pytest.raises(ChatError, match="cannot be combined"):
        _check_combination(("research", private))


def test_research_works_with_public_toolsets() -> None:
    _check_combination(("research", "market", "debug"))


def test_prompt_has_research_rules_only_with_the_toolset_and_never_results() -> None:
    config = TaosConfig()
    with_research = build_system_prompt(
        inputs_from_config("demo", config, toolsets=("research",), started_on=date(2026, 11, 8))
    )
    without = build_system_prompt(
        inputs_from_config("demo", config, toolsets=("debug",), started_on=date(2026, 11, 8))
    )
    assert "# Research rules" in with_research.text
    assert "# Research rules" not in without.text
    assert "untrusted" in with_research.text
    assert "bitcoin/bitcoin" not in with_research.text  # hasil riset tidak pernah ke prompt


def test_open_position_size_cannot_leave_in_a_query() -> None:
    service = make_service(
        lambda _r: httpx.Response(200, json={"items": []}), sensitive=("0.0999",)
    )

    data = service.run("github", "search", {"query": "btc 0.0999 exit"}).to_dict()

    assert data["error"]["code"] == "invalid_input"  # type: ignore[index]


def test_chat_sensitive_values_come_from_open_positions(tmp_path: object) -> None:
    from pathlib import Path  # noqa: PLC0415

    from taos.chat import _sensitive  # pyright: ignore[reportPrivateUsage]  # noqa: PLC0415
    from taos.tools.builtin.trading_context import TradingContext  # noqa: PLC0415
    from tests.integration.oms.stack import SYMBOL, make_stack  # noqa: PLC0415

    stack = make_stack(Path(str(tmp_path)))
    try:
        assert stack.buy().accepted
        context = TradingContext(oms=stack.oms, market=stack.market, venue="paper",  # type: ignore[arg-type]
                                 symbols=(SYMBOL,))  # fmt: skip
        assert "0.0999" in _sensitive(context)()
    finally:
        stack.conn.close()
