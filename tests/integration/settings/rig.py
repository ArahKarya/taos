"""Rig daemon U4a: profil sungguhan + ActionService + eksekutor setelan, jam bisa digeser."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, init_profile
from taos.journal import db
from taos.settings.files import file_hash
from taos.settings.store import SettingsStore
from taos.webactions.service import ActionService
from taos.webactions.settings import SettingsActions
from taos.webactions.settings_ops import SettingsOps
from taos.webactions.store import ActionStore

PROFILE = "demo"
LOGIN = "alice@example.com"
NOW = datetime(2026, 11, 12, 5, 0, tzinfo=UTC)
LIVE_MICRO = """# profil live micro (komentar operator)
mode: live_micro
equity_allocation: 300
venues:
  binance:
    type: ccxt
    exchange: binance
    testnet: true
risk:
  allowlist:
    binance: [BTC/USDT, ETH/USDT]
  max_order_pct: 2
dashboard:
  auth: tailnet
  operators: [alice@example.com]
"""
PAPER = (
    LIVE_MICRO.replace("mode: live_micro", "mode: paper")
    .replace(
        "  binance:\n    type: ccxt\n    exchange: binance\n    testnet: true\n",
        "  paper: {type: paper}\n",
    )
    .replace("binance: [BTC/USDT, ETH/USDT]", "paper: [BTC/USDT, ETH/USDT]")
)
BINANCE_KEY = "PLANTEDsecret" + "Q7" * 25 + "x"  # 64 alfanumerik, mudah di-grep
BINANCE_SECRET = "PLANTEDother" + "W3" * 26


@dataclass
class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now = self.now + timedelta(**delta)


@dataclass
class Daemon:
    paths: ProfilePaths
    service: ActionService
    settings: SettingsActions
    ops: SettingsOps
    clock: Clock
    restarts: list[str] = field(default_factory=list[str])
    restarted: threading.Event = field(default_factory=threading.Event)
    n: int = 0

    def act(self, action: str, body: dict[str, Any], login: str = LOGIN) -> dict[str, Any]:
        self.n += 1
        ident = {"login": login, "node": "alice-phone", "node_id": "nX1yZ2CNTRL", "tags": []}
        body = {"idempotency_key": f"idem-{self.n:04d}-abcdefghijkl", **body}
        return self.service.action({"action": action, "identity": ident, "peer": "100.64.0.9",
                                    "body": body})  # fmt: skip

    def base(self) -> str:
        return file_hash(self.paths.config.read_bytes())

    def apply(self, *changes: tuple[str, object]) -> dict[str, Any]:
        body = {"confirm": PROFILE, "base_hash": self.base(),
                "changes": [{"path": p, "value": v} for p, v in changes]}  # fmt: skip
        return self.act("settings-apply", body)


@contextmanager
def daemon(config: str = LIVE_MICRO, environ: dict[str, str] | None = None) -> Iterator[Daemon]:
    paths = init_profile(PROFILE).paths
    paths.config.write_text(config, encoding="utf-8")
    paths.config.chmod(0o640)
    paths.env.write_text(f"BINANCE_API_KEY={BINANCE_KEY}\nBINANCE_API_SECRET={BINANCE_SECRET}\n")
    paths.env.chmod(0o600)
    db.open_database(paths.state_db, "state").close()
    clock = Clock()
    store = SettingsStore(paths.state_db, clock=clock)
    settings = SettingsActions(paths, store, clock=clock)
    holder: list[Daemon] = []

    def restart() -> None:
        holder[0].restarts.append("restart")
        holder[0].restarted.set()

    loaded = load_config(paths.config)
    ops = SettingsOps(paths, loaded, store, lock=settings.lock, request_restart=restart,
                      environ=environ or {}, clock=clock)  # fmt: skip
    service = ActionService(PROFILE, loaded, ActionStore(paths.state_db, clock=clock),
                            {**settings.executors(), **ops.executors()})  # fmt: skip
    holder.append(Daemon(paths, service, settings, ops, clock))
    yield holder[0]
