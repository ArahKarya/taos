"""F4-3 (#69): gateway Telegram, perintah operator lewat Bot API (tiruan)."""

import logging
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest

from taos.config.profile import init_profile
from taos.domain.types import OrderIntent
from taos.gateway.commands import CommandRouter
from taos.gateway.service import GatewayService
from taos.gateway.telegram import TelegramAdapter, TelegramError
from taos.rpc.handlers import DaemonControl
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.gateway.fake_telegram import OPERATOR, TOKEN, FakeTelegram
from tests.integration.test_operator import FakeSource

D = Decimal
SYMBOL = "BTC/USDT"


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    built = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield built
    built.close()


@pytest.fixture
def telegram() -> FakeTelegram:
    return FakeTelegram()


def _service(telegram: FakeTelegram, runtime: TradingRuntime, **kw: Any) -> GatewayService:
    adapter = TelegramAdapter(TOKEN, client=telegram.client(), sleep=lambda _s: None)
    router = CommandRouter(DaemonControl(runtime, actor=f"operator:telegram:{OPERATOR}"),
                           runtime.paths, allowed_user_ids=(OPERATOR,), **kw)  # fmt: skip
    return GatewayService(adapter, router, sleep=lambda _s: None)


def _open(runtime: TradingRuntime) -> None:
    intent = OrderIntent(
        venue="paper", symbol=SYMBOL, side="buy", type="market", qty=D("0.1"),
        attached_stop_loss=D(97), rationale="test entry",
    )  # fmt: skip
    assert runtime.oms.submit(intent).accepted


def _say(service: GatewayService, telegram: FakeTelegram, text: str, **kw: Any) -> str:
    telegram.message(text, **kw)
    before = len(telegram.sent)
    service.poll_once()
    return "\n".join(telegram.replies()[before:])


# --- perintah -----------------------------------------------------------------------------


def test_status_and_positions(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    service = _service(telegram, runtime)
    _open(runtime)

    status = _say(service, telegram, "/status")
    positions = _say(service, telegram, "/positions")

    assert "kill switch: off" in status
    assert "mode paper" in status
    assert "BTC/USDT" in positions
    assert "native" in positions


def test_kill_is_immediate(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    service = _service(telegram, runtime)

    reply = _say(service, telegram, "/kill")

    assert "Kill switch ON" in reply
    assert runtime.oms.killswitch.state().global_mode == "kill"


def test_panic_needs_a_fresh_confirmation_code(
    telegram: FakeTelegram, runtime: TradingRuntime
) -> None:
    service = _service(telegram, runtime)
    _open(runtime)

    ask = _say(service, telegram, "/panic")
    code = ask.split("/confirm ")[1].split()[0]
    wrong = _say(service, telegram, "/confirm 000000")
    assert runtime.oms.killswitch.state().global_mode is None
    done = _say(service, telegram, f"/confirm {code}")
    again = _say(service, telegram, f"/confirm {code}")  # kode sekali pakai

    assert "Unknown or expired" in wrong
    assert "Panic ON" in done
    assert "1 position(s) closed" in done
    assert "Unknown or expired" in again
    assert runtime.oms.killswitch.state().global_mode == "panic"


def test_confirmation_expires(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    now = [__import__("time").time()]
    service = _service(telegram, runtime, clock=lambda: now[0])

    code = _say(service, telegram, "/resume").split("/confirm ")[1].split()[0]
    now[0] += 61
    reply = _say(service, telegram, f"/confirm {code}")

    assert "Unknown or expired" in reply


def test_resume_after_confirmation(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    service = _service(telegram, runtime)
    _say(service, telegram, "/kill")

    code = _say(service, telegram, "/resume").split("/confirm ")[1].split()[0]
    reply = _say(service, telegram, f"/confirm {code}")

    assert "Kill switch OFF" in reply
    assert runtime.oms.killswitch.state().global_mode is None


def test_pnl_strategies_why_and_help(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    service = _service(telegram, runtime)
    _open(runtime)
    order_id = runtime.oms.journal.connection.execute(
        "SELECT id FROM orders WHERE role = 'entry'"
    ).fetchone()[0]

    assert "realized" in _say(service, telegram, "/pnl")
    assert "ema-trend-4h" in _say(service, telegram, "/strategies")
    why = _say(service, telegram, f"/why {order_id[:8]}")
    assert "test entry" in why
    assert "approved" in why
    assert "/kill" in _say(service, telegram, "/help")
    assert "Unknown command" in _say(service, telegram, "/frobnicate")


def test_free_text_without_agent_explains(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    reply = _say(_service(telegram, runtime), telegram, "how is the market?")

    assert "commands" in reply.lower()


# --- keamanan -----------------------------------------------------------------------------


def test_strangers_and_groups_are_ignored(
    telegram: FakeTelegram, runtime: TradingRuntime, caplog: pytest.LogCaptureFixture
) -> None:
    service = _service(telegram, runtime)

    with caplog.at_level(logging.INFO):
        stranger = _say(service, telegram, "/kill", user=666)
        group = _say(service, telegram, "/kill", chat=-100123)  # operator, tapi di grup

    assert stranger == ""
    assert group == ""
    assert runtime.oms.killswitch.state().global_mode is None
    assert "666" in caplog.text
    assert "/kill" not in caplog.text  # isi pesan orang asing tidak dicatat


def test_stale_messages_after_downtime_are_dropped(
    telegram: FakeTelegram, runtime: TradingRuntime
) -> None:
    # Update yang tertunda saat daemon mati tidak dieksekusi buta setelah restart.
    service = _service(telegram, runtime)

    reply = _say(service, telegram, "/kill", age_s=600)

    assert "too old" in reply
    assert runtime.oms.killswitch.state().global_mode is None


def test_updates_are_acknowledged_once(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    service = _service(telegram, runtime)
    _say(service, telegram, "/kill")
    sent = len(telegram.sent)

    service.poll_once()

    assert len(telegram.sent) == sent  # offset maju: /kill tidak diproses dua kali


def test_token_never_reaches_logs_or_errors(
    telegram: FakeTelegram, runtime: TradingRuntime, caplog: pytest.LogCaptureFixture
) -> None:
    from taos.obs.logging import redact  # noqa: PLC0415

    service = _service(telegram, runtime)
    telegram.fail_next = 1
    with caplog.at_level(logging.DEBUG):
        service.poll_once()

    assert TOKEN not in caplog.text
    assert TOKEN not in redact(f"https://api.telegram.org/bot{TOKEN}/getUpdates")


def test_network_errors_back_off_and_recover(
    telegram: FakeTelegram, runtime: TradingRuntime
) -> None:
    waits: list[float] = []
    adapter = TelegramAdapter(TOKEN, client=telegram.client(), sleep=waits.append)
    router = CommandRouter(DaemonControl(runtime), runtime.paths, allowed_user_ids=(OPERATOR,))
    service = GatewayService(adapter, router, sleep=waits.append)
    telegram.fail_next = 3

    for _ in range(3):
        service.poll_once()
    telegram.message("/status")
    service.poll_once()

    assert waits[:3] == [2, 4, 8]  # backoff bertambah, dibatasi
    assert "kill switch" in telegram.replies()[-1]


def test_rate_limit_honours_retry_after(telegram: FakeTelegram) -> None:
    waits: list[float] = []
    adapter = TelegramAdapter(TOKEN, client=telegram.client(), sleep=waits.append)
    telegram.rate_limited = 1

    with pytest.raises(TelegramError, match="429"):
        adapter.poll()

    assert adapter.retry_after_s == 3


def test_long_replies_are_split(telegram: FakeTelegram) -> None:
    adapter = TelegramAdapter(TOKEN, client=telegram.client(), sleep=lambda _s: None)

    adapter.send(OPERATOR, "x" * 9000)

    assert [len(m["text"]) for m in telegram.sent] == [4000, 4000, 1000]


# --- edit_message (FR-GW-01) --------------------------------------------------------------


def test_send_returns_the_message_id_and_edit_replaces_the_text(telegram: FakeTelegram) -> None:
    adapter = TelegramAdapter(TOKEN, client=telegram.client())

    result = adapter.send(OPERATOR, "Thinking...")
    adapter.edit_message(OPERATOR, result.message_id or 0, "BTC is flat.")

    assert result.message_id == 1
    assert telegram.calls[-1] == "editMessageText"
    assert telegram.edits[0]["chat_id"] == OPERATOR
    assert telegram.replies() == ["BTC is flat."]


def test_long_edit_edits_the_first_chunk_and_sends_the_rest(telegram: FakeTelegram) -> None:
    adapter = TelegramAdapter(TOKEN, client=telegram.client())
    placeholder = adapter.send(OPERATOR, "Thinking...")

    adapter.edit_message(OPERATOR, placeholder.message_id or 0, "y" * 5000)

    assert [len(text) for text in telegram.replies()] == [4000, 1000]


def test_failed_edit_is_a_clean_error_without_the_token(telegram: FakeTelegram) -> None:
    adapter = TelegramAdapter(TOKEN, client=telegram.client())
    telegram.fail_edit = 1

    with pytest.raises(TelegramError, match="editMessageText: HTTP 400") as caught:
        adapter.edit_message(OPERATOR, 99, "answer")

    assert TOKEN not in str(caught.value)
    assert telegram.sent == []  # potongan sisa tidak dikirim bila edit pertama gagal


# --- layanan di daemon --------------------------------------------------------------------


def test_service_thread_answers_and_stops(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    import time  # noqa: PLC0415

    adapter = TelegramAdapter(TOKEN, client=telegram.client())
    router = CommandRouter(DaemonControl(runtime), runtime.paths, allowed_user_ids=(OPERATOR,))
    service = GatewayService(adapter, router, poll_interval_s=1)
    telegram.message("/status")

    service.start()
    try:
        deadline = time.monotonic() + 5
        while not telegram.sent and time.monotonic() < deadline:
            time.sleep(0.05)
        assert service.alive()
    finally:
        service.stop()

    assert "kill switch" in telegram.replies()[0]
    assert not service.alive()


def test_reply_failure_does_not_stop_the_loop(
    telegram: FakeTelegram, runtime: TradingRuntime
) -> None:
    telegram.message("/status")
    original = telegram._handle  # pyright: ignore[reportPrivateUsage]

    def drop_send(request: Any) -> Any:
        if request.url.path.endswith("sendMessage"):
            raise __import__("httpx").ConnectError("down", request=request)
        return original(request)

    telegram._handle = drop_send  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage]
    service = _service(telegram, runtime)
    service.poll_once()  # tidak melempar

    assert telegram.sent == []


def test_taos_run_starts_the_gateway_when_configured(telegram: FakeTelegram) -> None:
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415

    from taos.run import RunOptions, run_profile  # noqa: PLC0415

    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
        f"gateway:\n  telegram:\n    allowed_user_ids: [{OPERATOR}]\n    poll_interval_s: 1\n",
        encoding="utf-8",
    )
    paths.env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\n", encoding="utf-8")
    paths.env.chmod(0o600)
    telegram.message("/status")
    stop = threading.Event()
    output: list[str] = []
    codes: list[int] = []
    thread = threading.Thread(target=lambda: codes.append(run_profile(
        RunOptions("demo", tick_interval_s=0.01), write=output.append, stop=stop,
        market_source=FakeSource(), telegram_client=telegram.client(),  # type: ignore[arg-type]
    )))  # fmt: skip
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not telegram.sent and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        stop.set()
        thread.join(15)

    assert codes == [0], output
    assert any("Telegram gateway on" in line for line in output)
    assert "kill switch" in telegram.replies()[0]


def test_taos_run_without_token_warns_and_keeps_running() -> None:
    import threading  # noqa: PLC0415

    from taos.run import RunOptions, run_profile  # noqa: PLC0415

    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
        f"gateway:\n  telegram:\n    allowed_user_ids: [{OPERATOR}]\n",
        encoding="utf-8",
    )
    stop = threading.Event()
    stop.set()
    output: list[str] = []

    code = run_profile(RunOptions("demo"), write=output.append, stop=stop,
                       market_source=FakeSource())  # type: ignore[arg-type]  # fmt: skip

    assert code == 0, output
    assert any("Telegram gateway off" in line for line in output)


# --- review keamanan #77 ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://api.telegram.org", True),
        ("http://127.0.0.1:8081", True),
        ("http://localhost:8081", True),
        ("http://100.101.203.54:8081", True),  # Tailscale (WireGuard)
        ("http://192.168.1.10:8081", False),  # LAN: token dan perintah bisa disadap
        ("http://relay.example.com", False),
    ],
)
def test_plain_http_only_for_loopback_or_tailscale(url: str, ok: bool) -> None:
    from pydantic import ValidationError  # noqa: PLC0415

    from taos.config.schema import TelegramConfig  # noqa: PLC0415

    if ok:
        assert TelegramConfig(base_url=url).base_url == url
    else:
        with pytest.raises(ValidationError, match="https"):
            TelegramConfig(base_url=url)


def test_messages_without_date_or_from_the_future_are_refused(
    telegram: FakeTelegram, runtime: TradingRuntime
) -> None:
    service = _service(telegram, runtime)

    no_date = _say(service, telegram, "/kill", age_s=int(__import__("time").time()))  # date = 0
    future = _say(service, telegram, "/kill", age_s=-600)

    assert "too old" in no_date or "clock" in no_date
    assert "clock" in future
    assert runtime.oms.killswitch.state().global_mode is None


def test_pending_confirmations_are_pruned_and_capped(
    telegram: FakeTelegram, runtime: TradingRuntime
) -> None:
    now = [1000.0]
    router = CommandRouter(DaemonControl(runtime), runtime.paths, allowed_user_ids=(OPERATOR,),
                           clock=lambda: now[0])  # fmt: skip
    from taos.gateway.base import IncomingMessage  # noqa: PLC0415

    def ask() -> None:
        router.handle(IncomingMessage(OPERATOR, OPERATOR, "private", "/panic", int(now[0])))

    for _ in range(20):
        ask()
    assert len(router._pending) == 5  # pyright: ignore[reportPrivateUsage]
    now[0] += 61
    ask()
    assert len(router._pending) == 1  # pyright: ignore[reportPrivateUsage]


def test_why_treats_wildcards_literally(telegram: FakeTelegram, runtime: TradingRuntime) -> None:
    service = _service(telegram, runtime)
    _open(runtime)

    reply = _say(service, telegram, "/why %%%%%%")

    assert "no order matches" in reply


def test_odd_server_replies_are_clean_errors(telegram: FakeTelegram) -> None:
    import httpx  # noqa: PLC0415

    replies = iter([
        httpx.Response(200, json=["not", "a", "dict"]),
        httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 10**9}}),
    ])  # fmt: skip
    client = httpx.Client(transport=httpx.MockTransport(lambda _r: next(replies)))
    adapter = TelegramAdapter(TOKEN, client=client)

    with pytest.raises(TelegramError, match="unreadable"):
        adapter.poll()
    with pytest.raises(TelegramError, match="429"):
        adapter.poll()
    assert adapter.retry_after_s == 300


def test_stranger_logging_is_rate_limited(
    telegram: FakeTelegram, runtime: TradingRuntime, caplog: pytest.LogCaptureFixture
) -> None:
    service = _service(telegram, runtime)

    with caplog.at_level(logging.WARNING, logger="taos.gateway"):
        for _ in range(10):
            _say(service, telegram, "spam", user=777)

    assert caplog.text.count("777") == 1


def test_taos_run_routes_free_text_to_the_agent(telegram: FakeTelegram) -> None:
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415

    from taos.llm.scripted import ScriptedModelClient  # noqa: PLC0415
    from taos.llm.types import NormalizedResponse, Usage  # noqa: PLC0415
    from taos.run import RunOptions, run_profile  # noqa: PLC0415

    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
        f"gateway:\n  telegram:\n    allowed_user_ids: [{OPERATOR}]\n    poll_interval_s: 1\n",
        encoding="utf-8",
    )
    paths.env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\n", encoding="utf-8")
    paths.env.chmod(0o600)
    model = ScriptedModelClient((NormalizedResponse("Market is calm.", (), "stop", Usage(1, 1),
                                                    "m"),))  # fmt: skip
    telegram.message("how is the market?")
    stop = threading.Event()
    output: list[str] = []
    thread = threading.Thread(target=lambda: run_profile(
        RunOptions("demo", tick_interval_s=0.01), write=output.append, stop=stop,
        market_source=FakeSource(), telegram_client=telegram.client(), model=model,  # type: ignore[arg-type]
    ))  # fmt: skip
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while "Market is calm." not in telegram.replies() and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        stop.set()
        thread.join(20)

    # Placeholder "Thinking..." diedit menjadi jawaban: satu pesan, bukan dua (FR-GW-01).
    assert telegram.calls.count("sendMessage") == 1
    assert telegram.edits[0]["text"] == "Market is calm."
    assert telegram.replies() == ["Market is calm."]
    assert any("free chat on" in line for line in output)


def test_operator_commands_are_logged_without_content(
    telegram: FakeTelegram, runtime: TradingRuntime, caplog: pytest.LogCaptureFixture
) -> None:
    """#70: "kok tidak dibalas" harus bisa ditelusuri dari log, tanpa mencatat isi pesan."""
    service = _service(telegram, runtime)

    with caplog.at_level(logging.INFO):
        _say(service, telegram, "/status")
        _say(service, telegram, "rahasia saya 12345")

    assert "gateway: /status from operator" in caplog.text
    assert "gateway: free text from operator" in caplog.text
    assert "rahasia" not in caplog.text
