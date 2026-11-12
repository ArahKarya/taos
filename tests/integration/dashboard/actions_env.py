"""Rig U3: daemon paper sungguhan (socket UI + aksi web) + dashboard tailnet + LocalAPI palsu.

Satu-satunya yang dipalsukan: identitas (LocalAPI tailscaled palsu), cek pemisahan hak (di test
semua berjalan sebagai satu user unix; buktinya ada di test privsep), proses anak backtest, dan
model LLM (skrip). Jalur aksi (dashboard -> rpc-ui.sock -> ActionService -> eksekutor -> OMS /
journal) adalah kode produksi.
"""

import os
import shutil
import tempfile
import threading
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, init_profile
from taos.dashboard.identity import PrivsepCache
from taos.gateway.agent_chat import AgentDesk, build_agent_factory
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import NormalizedResponse, Usage
from taos.run import serve_ui_rpc
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.tailnet.whois import WhoisCache, socket_lookup
from taos.webactions.chat import WebChannel, web_factory_for
from taos.webactions.wiring import WebActions, WebParts, build_web_actions
from tests.fake_localapi import FakeLocalApi, fake_localapi, not_local, whois_body
from tests.integration.dashboard.test_server import serving
from tests.integration.test_operator import FakeSource

LOGIN = "alice@example.com"
PROFILE = "demo"
CONFIG = (
    "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
    "dashboard:\n  auth: tailnet\n  operators: [alice@example.com]\n"
    "scheduler:\n  pipelines:\n    - {name: majors, every: 4h}\n"
)
TEMPLATE = """\
description: majors
tasks:
  - {key: scan, kind: market_scan, payload: {timeframe: 4h, lookback: 6, top: 1}}
"""
STRATEGY = """\
---
name: ema-trend
description: test strategy
version: 1.0.0
status: active
created_by: operator
decision_mode: script
signals:
  - { type: ema_cross, fast: 20, slow: 50 }
stop: { type: atr_stop, period: 14, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 4h
schedule: "5 */4 * * *"
---
# Playbook
"""


@dataclass
class FakeChild:
    """Proses anak backtest palsu: selesai saat `release` di-set, atau dibunuh lewat killpg."""

    out: bytes = b'{"kind": "run", "metrics": {"net_return_pct": "1.5", "trades": 3}}'
    code: int = 0
    release: threading.Event = field(default_factory=threading.Event)
    pid: int = 0
    returncode: int | None = None

    def communicate(
        self,
        input: bytes | None = None,
        timeout: float | None = None,
    ) -> tuple[bytes, bytes]:
        self.release.wait(timeout)
        self.returncode = self.code
        return self.out, b""

    def wait(self, timeout: float | None = None) -> int:
        self.release.wait(timeout)
        return self.code


@dataclass
class Spawner:
    children: list[FakeChild] = field(default_factory=list[FakeChild])
    argv: list[list[str]] = field(default_factory=list[list[str]])

    def __call__(self, argv: Sequence[str], env: dict[str, str]) -> FakeChild:
        child = FakeChild()
        self.children.append(child)
        self.argv.append(list(argv))
        assert "TAOS_HOME" in env
        return child


@dataclass
class Rig:
    url: str
    paths: ProfilePaths
    runtime: TradingRuntime
    api: FakeLocalApi
    web: WebActions
    spawner: Spawner
    model: ScriptedModelClient

    def post(self, name: str, body: dict[str, Any], **headers: str) -> httpx.Response:
        base = {"Origin": self.url, "X-TAOS-Action": "1"}
        return httpx.post(f"{self.url}/api/v1/profiles/{PROFILE}/actions/{name}", json=body,
                          headers={**base, **headers}, timeout=30)  # fmt: skip

    def get(self, path: str, **params: str) -> httpx.Response:
        return httpx.get(f"{self.url}/api/v1/profiles/{PROFILE}/{path}", params=params,
                         timeout=30)  # fmt: skip


def key(n: int = 0) -> str:
    return f"idem-{n:04d}-abcdefghijkl"


@contextmanager
def short_home() -> Iterator[Path]:
    home = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    old = os.environ.get("TAOS_HOME")
    os.environ["TAOS_HOME"] = str(home)
    try:
        yield home
    finally:
        if old is not None:
            os.environ["TAOS_HOME"] = old
        shutil.rmtree(home, ignore_errors=True)


def _profile(config: str) -> ProfilePaths:
    paths = init_profile(PROFILE).paths
    paths.config.write_text(config, encoding="utf-8")
    (paths.root / "pipelines").mkdir()
    (paths.root / "pipelines" / "majors.yaml").write_text(TEMPLATE, encoding="utf-8")
    folder = paths.skills / "ema-trend"
    folder.mkdir()
    (folder / "SKILL.md").write_text(STRATEGY, encoding="utf-8")
    return paths


def _model() -> ScriptedModelClient:
    return ScriptedModelClient(
        [NormalizedResponse(f"pong {i}", (), "stop", Usage(1, 1), "m") for i in range(20)]
    )


@contextmanager
def rig(config: str = CONFIG, *, with_desk: bool = True, web_desk: bool = True) -> Iterator[Rig]:
    with short_home(), ExitStack() as stack:
        paths = _profile(config)
        runtime = build_paper_runtime(PROFILE, source=FakeSource(), with_cache=False)
        stack.callback(runtime.close)
        loaded = load_config(paths.config)
        model = _model()
        channel = WebChannel(paths.state_db)
        desk = None
        if with_desk:
            desk = AgentDesk(
                build_agent_factory(runtime, loaded, model), channel.send, runtime=runtime,
                config=loaded, placeholder=channel,
                factory_for=web_factory_for(runtime, loaded, model) if web_desk else None,
            )  # fmt: skip
            channel.session_of = desk.session_of
            desk.start()
            stack.callback(desk.stop)
        spawner = Spawner()
        parts = WebParts(desk=desk, channel=channel, spawn=spawner,
                         interrupt=desk.interrupt if desk else None)  # fmt: skip
        web = build_web_actions(paths, loaded, runtime, stack, parts)
        assert serve_ui_rpc(paths, runtime, stack, lambda _l: None, web.handlers(), web.info)
        api = stack.enter_context(fake_localapi())
        api.set("127.0.0.1", whois_body(LOGIN))
        lookup = socket_lookup(api.path, owner_uid=os.getuid())
        whois = WhoisCache(lookup, ttl_s=0.0, failure_ttl_s=0.0)
        url = stack.enter_context(serving(
            (PROFILE,), auth_mode="tailnet", trust_loopback=True, operators=(LOGIN,),
            whois=whois, privsep=PrivsepCache((PROFILE,), check=lambda _n: None),
        local_peer=not_local,
        ))  # fmt: skip
        yield Rig(url, paths, runtime, api, web, spawner, model)
