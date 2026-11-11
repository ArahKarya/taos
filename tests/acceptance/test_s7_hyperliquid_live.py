"""S7 (F6L-3 #119): profil `live_micro` Hyperliquid testnet lewat runtime builder sungguhan.

Klien CCXT tiruan (`FakeHyperliquid`, tanpa jaringan) di belakang `HyperliquidVenue`; data pasar
lewat `HyperliquidPublicSource` dengan transport tiruan. Startup menolak wallet tak terverifikasi
dan mainnet; short 2x dengan stop native; stop-out; funding; dead-man heartbeat; stop yang
dibatalkan venue (dead-man terpicu) dipasang ulang sebelum order pembuka baru; panic; tanpa float
dan tanpa kunci di log.
"""

import logging
import os
import sqlite3
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import ccxt
import httpx
import pytest

from taos.config.loader import ConfigError
from taos.config.profile import init_profile, profile_paths
from taos.config.schema import TaosConfig, VenueConfig
from taos.config.secrets import Secrets
from taos.deadman import DeadManLoop
from taos.domain.types import OrderIntent
from taos.live_runtime import build_live_runtime
from taos.marketdata.hyperliquid_public import HyperliquidPublicSource
from taos.oms.panic import enforce
from taos.oms.reconcile import reconcile
from taos.runtime import RuntimeConfigError, TradingRuntime
from taos.venues.hyperliquid import HyperliquidVenue
from taos.venues.hyperliquid_codec import cloid_of
from taos.venues.hyperliquid_setup import PostInfo
from tests.acceptance.test_s6_perps import HyperliquidStub
from tests.integration.venues.fake_hyperliquid import ACCOUNT, SECRET, FakeHyperliquid

D = Decimal
SYMBOL = "BTC/USDC:USDC"
PROFILE = "hl-testnet"
CONFIG = """\
mode: {mode}
base_currency: USDC
equity_allocation: 1000
venues:
  hl: {{type: ccxt, exchange: hyperliquid, market: perp, testnet: {testnet}}}
risk:
  allowlist:
    hl: ["BTC/USDC:USDC"]
"""
Json = dict[str, object]


def _ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


class LiveFake(FakeHyperliquid):
    """Fake yang juga memegang posisi, memicu stop, dan bisa 'menjalankan' dead-man switch."""

    def __init__(self) -> None:
        super().__init__()
        self.mids["BTC"] = "100"
        self.leverage: dict[int, int] = {}
        self.size = D(0)
        self.entry = D(0)

    def _do_updateLeverage(self, action: Json) -> object:  # noqa: N802 - nama API
        self.leverage[cast("int", action["asset"])] = cast("int", action["leverage"])
        return super()._do_updateLeverage(action)

    def add_fill(self, **kw: Any) -> Json:  # type: ignore[override]
        self.now_ms = _ms()
        row = super().add_fill(**kw)
        signed = D(str(row["sz"])) * (1 if row["side"] == "B" else -1)
        new = self.size + signed
        if self.size == 0 or (self.size > 0) == (signed > 0):
            self.entry = (self.entry * abs(self.size) + D(str(row["px"])) * abs(signed)) / abs(new)
        self.size = new
        self._publish_position()
        return row

    def _publish_position(self) -> None:
        if self.size == 0:
            self.positions = []
            return
        lev = self.leverage.get(1, 1)
        margin = abs(self.size) * self.entry / lev
        self.positions = [{
            "coin": "BTC", "szi": str(self.size), "entryPx": str(self.entry),
            "marginUsed": str(margin), "leverage": {"type": "isolated", "value": lev},
            "liquidationPx": None, "positionValue": str(abs(self.size) * self.entry),
        }]  # fmt: skip

    def cross(self, price: str) -> None:
        """Harga bergerak; stop market yang tersentuh terisi di harga itu."""
        self.mids["BTC"] = price
        px = D(price)
        for entry in list(self.orders.values()):
            order = cast("Json", entry["order"])
            if entry["status"] != "open" or not order["isTrigger"]:
                continue
            trigger = D(str(order["triggerPx"]))
            buy = order["side"] == "B"
            if (buy and px >= trigger) or (not buy and px <= trigger):
                entry["status"] = "filled"
                size = str(order["origSz"])
                order["sz"] = "0.0"
                self.add_fill(coin="BTC", px=price, sz=size, side=str(order["side"]),
                              oid=cast("int", order["oid"]),
                              cloid=cast("str | None", order["cloid"]))  # fmt: skip

    def fire_dead_man(self) -> None:
        """Tenggat scheduleCancel lewat: venue membatalkan SEMUA order terbuka (juga stop)."""
        for entry in self.orders.values():
            if entry["status"] == "open":
                entry["status"] = "scheduledCancel"

    def open_triggers(self) -> list[Json]:
        return [cast("Json", e["order"]) for e in self.orders.values()
                if e["status"] == "open" and cast("Json", e["order"])["isTrigger"]]  # fmt: skip


def _agent_info(verified: bool = True) -> PostInfo:
    def post(body: Json) -> object:
        if body["type"] == "extraAgents":
            return []
        role = {"role": "agent", "data": {"user": ACCOUNT}} if verified else {"role": "user"}
        return role

    return post


class World:
    def __init__(self) -> None:
        self.fake = LiveFake()
        self.stub = HyperliquidStub()
        self.factory_calls = 0

    def client(self, _config: VenueConfig, _secrets: Secrets) -> LiveFake:
        self.factory_calls += 1
        return self.fake

    def source(self) -> HyperliquidPublicSource:
        client = httpx.Client(transport=httpx.MockTransport(self.stub.handle))
        return HyperliquidPublicSource(client=client, sleep=lambda _s: None)

    def price(self, price: str) -> None:
        self.stub.mid = D(price)
        self.fake.cross(price)

    def build(self, *, verified: bool = True, **kw: Any) -> TradingRuntime:
        runtime, _note = build_live_runtime(
            PROFILE, client_factory=self.client, source=self.source(), with_cache=False,
            info_factory=lambda _c: _agent_info(verified), **kw,
        )  # fmt: skip
        return runtime


def _profile(*, testnet: str = "true", mode: str = "live_micro") -> None:
    paths = profile_paths(PROFILE) if profile_paths(PROFILE).root.exists() else init_profile(
        PROFILE).paths  # fmt: skip
    paths.config.write_text(CONFIG.format(testnet=testnet, mode=mode), encoding="utf-8")
    paths.env.write_text(
        f"HYPERLIQUID_ACCOUNT_ADDRESS={ACCOUNT}\nHYPERLIQUID_API_WALLET_KEY={SECRET}\n",
        encoding="utf-8",
    )
    os.chmod(paths.env, 0o600)


@pytest.fixture
def world(caplog: pytest.LogCaptureFixture) -> Iterator[World]:
    caplog.set_level(logging.DEBUG)
    _profile()
    yield World()
    # (h) kunci tidak pernah muncul di log mana pun selama skenario.
    assert SECRET not in caplog.text
    assert SECRET.removeprefix("0x") not in caplog.text


@pytest.fixture
def runtime(world: World) -> Iterator[TradingRuntime]:
    built = world.build()
    yield built
    built.close()


def _short(runtime: TradingRuntime, qty: str = "0.12", stop: str = "103") -> Any:
    intent = OrderIntent(venue="hl", symbol=SYMBOL, side="sell", type="market", qty=D(qty),
                         attached_stop_loss=D(stop), leverage=D(2),
                         created_at=datetime.now(UTC))  # fmt: skip
    return runtime.oms.submit(intent)


def _last_reconciliation(runtime: TradingRuntime) -> str:
    row = runtime.connection.execute(
        "SELECT status FROM reconciliations WHERE venue = 'hl' ORDER BY at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    return str(row[0]) if row else "none"


def _kinds(actions: list[Json]) -> list[str]:
    out: list[str] = []
    for action in actions:
        if action["type"] != "order":
            out.append(str(action["type"]))
            continue
        wire = cast("Json", cast("list[object]", action["orders"])[0])
        out.append("stop" if "trigger" in cast("Json", wire["t"]) else
                   ("close" if wire["r"] else "open"))  # fmt: skip
    return out


# --- (a) startup ---------------------------------------------------------------------------


def test_startup_refuses_an_unverified_api_wallet(world: World) -> None:
    with pytest.raises(RuntimeConfigError, match="not an approved API wallet"):
        world.build(verified=False)
    assert world.fake.actions == []


def test_startup_refuses_mainnet_before_reading_any_secret(world: World) -> None:
    _profile(testnet="false")
    with pytest.raises(ConfigError, match="mainnet belum didukung"):
        world.build()

    # Config yang dirakit tanpa loader (melewati validasi kombinasi) tetap ditolak runtime.
    raw = TaosConfig.model_validate({
        "mode": "live_micro", "base_currency": "USDC", "equity_allocation": "1000",
        "venues": {"hl": {"type": "ccxt", "exchange": "hyperliquid", "market": "perp"}},
        "risk": {"allowlist": {"hl": [SYMBOL]}},
    })  # fmt: skip
    with pytest.raises(RuntimeConfigError, match="mainnet belum didukung"):
        world.build(config=raw)
    assert world.factory_calls == 0


def test_shadow_is_refused_for_hyperliquid(world: World) -> None:
    _profile(mode="shadow")

    with pytest.raises(RuntimeConfigError, match="shadow mode is not supported"):
        world.build()


def test_runtime_wires_the_hyperliquid_venue_and_dead_man(runtime: TradingRuntime) -> None:
    assert isinstance(runtime.venue, HyperliquidVenue)
    assert isinstance(runtime.deadman, DeadManLoop)
    assert (runtime.deadman.interval_s, runtime.deadman.deadline_s) == (60, 180)
    assert runtime.oms.snapshot().fee_rate == D("0.00045")
    assert _last_reconciliation(runtime) == "ok"


# --- (b)(c)(d) short, stop-out, funding ----------------------------------------------------


def test_short_with_native_stop_reconciles(world: World, runtime: TradingRuntime) -> None:
    opened = _short(runtime)

    assert opened.accepted, opened.reason
    assert world.fake.leverage == {1: 2}
    [stop] = world.fake.open_triggers()
    assert (stop["side"], stop["triggerPx"], stop["reduceOnly"]) == ("B", "103", True)
    position = runtime.oms.journal.position("hl", SYMBOL)
    assert position is not None
    assert (position.qty, position.stop_mode) == (D("-0.12"), "native")
    assert reconcile(runtime.oms) == "ok"


def test_price_through_the_stop_flattens_with_a_loss(world: World, runtime: TradingRuntime) -> None:
    assert _short(runtime).accepted

    world.price("104")
    runtime.oms.sync()

    position = runtime.oms.journal.position("hl", SYMBOL)
    assert position is not None
    assert position.qty == 0
    assert position.realized_pnl < 0
    assert world.fake.positions == []
    assert reconcile(runtime.oms) == "ok"


def test_funding_lands_in_pnl(world: World, runtime: TradingRuntime) -> None:
    assert _short(runtime).accepted
    before = runtime.oms.journal.position("hl", SYMBOL)
    assert before is not None
    world.fake.funding.append({
        "time": _ms(), "hash": "0x" + "ab" * 32,
        "delta": {"type": "funding", "coin": "BTC", "usdc": "0.0012", "szi": "-0.12",
                  "fundingRate": "0.0001", "nSamples": None},
    })  # fmt: skip

    runtime.oms.sync()

    after = runtime.oms.journal.position("hl", SYMBOL)
    assert after is not None
    assert after.realized_pnl == before.realized_pnl + D("0.0012")
    rows = runtime.connection.execute("SELECT amount FROM perp_events WHERE kind = 'funding'")
    assert [D(r[0]) for r in rows] == [D("0.0012")]


# --- (e) dead-man heartbeat ----------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.offset = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset


def test_dead_man_heartbeat_keeps_pushing_the_deadline(world: World) -> None:
    clock = Clock()
    runtime = world.build(clock=clock)
    try:
        assert runtime.deadman is not None
        deadlines: list[int] = []
        for _ in range(3):
            now_ms = int(clock().timestamp() * 1000)
            assert runtime.deadman.tick() is True
            action = world.fake.actions[-1]
            assert action["type"] == "scheduleCancel"
            deadlines.append(cast("int", action["time"]))
            assert deadlines[-1] - now_ms >= 179_000  # ~3 menit ke depan
            clock.offset += timedelta(seconds=60)
        assert deadlines == sorted(deadlines)
        assert len(set(deadlines)) == 3
    finally:
        runtime.close()
    # Shutdown bersih menghapus jadwal agar stop proteksi tetap hidup.
    assert world.fake.actions[-1] == {"type": "scheduleCancel"}


def test_dead_man_failure_never_stops_trading(world: World, runtime: TradingRuntime) -> None:
    world.fake.fail["scheduleCancel"] = ccxt.RequestTimeout("hyperliquid POST timed out")
    assert runtime.deadman is not None
    assert runtime.deadman.tick() is False

    assert _short(runtime).accepted


# --- (f) dead-man fired while TAOS was down ------------------------------------------------


def _fired_and_restarted(world: World, **kw: Any) -> TradingRuntime:
    first = world.build()
    assert _short(first).accepted
    first.close()
    world.fake.fire_dead_man()
    assert world.fake.open_triggers() == []
    world.fake.actions.clear()
    return world.build(**kw)


def test_restart_replaces_the_cancelled_stop_at_the_journal_price(world: World) -> None:
    runtime = _fired_and_restarted(world)
    try:
        [stop] = world.fake.open_triggers()
        assert (stop["triggerPx"], stop["sz"], stop["reduceOnly"]) == ("103", "0.12", True)
        # Heartbeat dulu (tenggat basi run yang crash tak bisa membatalkan stop baru), lalu stop
        # dipasang ulang saat startup.
        assert _kinds(world.fake.actions) == ["scheduleCancel", "stop"]
        assert "time" in world.fake.actions[0]
        assert _last_reconciliation(runtime) == "ok"
        assert _short(runtime).accepted
        assert _kinds(world.fake.actions)[:3] == ["scheduleCancel", "stop", "open"]
    finally:
        runtime.close()


def test_without_startup_reconcile_the_stop_still_comes_before_a_new_opening(
    world: World,
) -> None:
    runtime = _fired_and_restarted(world, reconcile_on_start=False)
    try:
        assert world.fake.actions == []
        runtime.feed.poll_once()
        runtime.guardian_feed.poll_once()
        assert _short(runtime).accepted

        kinds = _kinds(world.fake.actions)
        assert "stop" in kinds
        assert kinds.index("stop") < kinds.index("open")
        [stop] = [s for s in world.fake.open_triggers() if s["sz"] == "0.24"]
        assert stop["triggerPx"] == "103"  # tidak pernah dilonggarkan
    finally:
        runtime.close()


# --- (g) panic, (h) tanpa float ------------------------------------------------------------


def test_panic_closes_the_position(world: World, runtime: TradingRuntime) -> None:
    assert _short(runtime).accepted
    runtime.oms.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")

    enforce(runtime.oms)
    runtime.oms.sync()

    position = runtime.oms.journal.position("hl", SYMBOL)
    assert position is not None
    assert position.qty == 0
    assert world.fake.positions == []
    assert world.fake.open_triggers() == []


def _floats(value: object) -> list[object]:
    if isinstance(value, float):
        return [value]
    if isinstance(value, Mapping):
        return [f for v in cast("Mapping[str, object]", value).values() for f in _floats(v)]
    if isinstance(value, list | tuple):
        return [f for v in cast("list[object]", value) for f in _floats(v)]
    return []


def test_money_paths_carry_no_float(world: World, runtime: TradingRuntime) -> None:
    assert _short(runtime).accepted
    world.price("104")
    runtime.oms.sync()

    assert _floats(world.fake.actions) == []  # yang ditandatangani dan dikirim
    position = runtime.oms.journal.position("hl", SYMBOL)
    assert position is not None
    money = (position.qty, position.avg_entry, position.realized_pnl)
    assert all(isinstance(v, Decimal) for v in money)
    typed = runtime.connection.execute(
        "SELECT typeof(qty), typeof(avg_entry), typeof(realized_pnl) FROM positions"
    ).fetchall()
    assert {t for row in typed for t in row} == {"text"}


# --- review B15 #124 -----------------------------------------------------------------------


def _resting_entry(runtime: TradingRuntime) -> Any:
    intent = OrderIntent(venue="hl", symbol=SYMBOL, side="sell", type="limit", qty=D("0.12"),
                         limit_price=D("100.5"), attached_stop_loss=D(103), leverage=D(2),
                         created_at=datetime.now(UTC))  # fmt: skip
    return runtime.oms.submit(intent)


def _status(world: World, cid: str) -> str:
    return str(world.fake.orders[cloid_of(cid)]["status"])


def test_shutdown_cancels_resting_entries_keeps_stops_then_clears(world: World) -> None:
    runtime = world.build()
    assert _short(runtime).accepted
    entry = _resting_entry(runtime)
    assert entry.accepted, entry.reason
    assert runtime.deadman is not None
    assert runtime.deadman.tick() is True

    runtime.close()

    assert _status(world, entry.client_order_id) == "canceled"
    assert len(world.fake.open_triggers()) == 1  # stop proteksi tetap hidup
    assert world.fake.actions[-1] == {"type": "scheduleCancel"}


def test_shutdown_leaves_the_schedule_armed_when_an_entry_cannot_be_cancelled(
    world: World,
) -> None:
    runtime = world.build()
    entry = _resting_entry(runtime)
    assert entry.accepted, entry.reason
    world.fake.fail["cancelByCloid"] = ccxt.RequestTimeout("hyperliquid POST timed out")

    runtime.close()

    assert _status(world, entry.client_order_id) == "open"
    schedules = [a for a in world.fake.actions if a["type"] == "scheduleCancel"]
    assert schedules
    assert all("time" in a for a in schedules)  # jadwal tidak pernah dihapus


def test_market_slippage_above_emergency_is_refused_on_every_build_path(world: World) -> None:
    raw = TaosConfig.model_validate({
        "mode": "live_micro", "base_currency": "USDC", "equity_allocation": "1000",
        "venues": {"hl": {"type": "ccxt", "exchange": "hyperliquid", "market": "perp",
                          "testnet": True, "market_slippage_pct": "5"}},
        "risk": {"allowlist": {"hl": [SYMBOL]}},
    })  # fmt: skip
    with pytest.raises(RuntimeConfigError, match="emergency_slippage_pct"):
        world.build(config=raw)
    assert world.factory_calls == 0


# --- (i) operator diberi tahu lewat Telegram saat heartbeat gagal (#126) ----------------------


def _outbox(state_db: Path) -> list[tuple[int, str]]:
    conn = sqlite3.connect(state_db)
    try:
        rows = conn.execute("SELECT chat_id, text FROM notify_outbox").fetchall()
    finally:
        conn.close()
    return [(int(r[0]), str(r[1])) for r in rows]


def _failing_beats(runtime: TradingRuntime, world: World, count: int) -> None:
    deadman = runtime.deadman
    assert isinstance(deadman, DeadManLoop)
    for _ in range(count):
        world.fake.fail["scheduleCancel"] = ccxt.RequestTimeout("hyperliquid POST timed out")
        assert deadman.beat() is False


def test_repeated_heartbeat_failures_reach_the_telegram_outbox(world: World) -> None:
    paths = profile_paths(PROFILE)
    paths.config.write_text(
        paths.config.read_text(encoding="utf-8")
        + "gateway:\n  telegram:\n    allowed_user_ids: [738]\n    notify_level: errors\n",
        encoding="utf-8",
    )
    runtime = world.build()
    try:
        _failing_beats(runtime, world, 3)
        queued = _outbox(paths.state_db)
    finally:
        runtime.close()

    assert len(queued) == 1
    chat_id, text = queued[0]
    assert chat_id == 738
    assert "Dead-man switch hl" in text
    assert "VenueError" in text  # jenis saja; pesan mentah venue tidak dikirim
    assert SECRET not in text


def test_no_outbox_rows_when_notifications_are_off(world: World) -> None:
    paths = profile_paths(PROFILE)
    paths.config.write_text(
        paths.config.read_text(encoding="utf-8")
        + "gateway:\n  telegram:\n    allowed_user_ids: [738]\n    notify_level: none\n",
        encoding="utf-8",
    )
    runtime = world.build()
    try:
        _failing_beats(runtime, world, 3)
        queued = _outbox(paths.state_db)
    finally:
        runtime.close()

    assert queued == []
