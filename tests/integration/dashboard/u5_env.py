"""Rig U5: daemon (socket UI + aksi web + promosi) + dashboard tailnet + LocalAPI palsu.

Profil di disk = shadow Binance (yang dinilai `taos profile promote`). Runtime trading = paper
pada journal yang sama (tanpa jaringan); mode yang "dijalankan" daemon adalah config yang
diteruskan ke `build_web_actions` (bawaan: config disk). Yang dipalsukan: identitas, jam
promosi, cek pemisahan hak (semua test berjalan sebagai satu user unix), jumlah posisi terbuka.
Jalur dashboard -> rpc-ui.sock -> ActionService -> PromotionActions -> config/journal = produksi.
"""

import os
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from taos.config.loader import load_config, parse_config
from taos.config.profile import ProfilePaths, init_profile, profile_paths
from taos.dashboard.identity import PrivsepCache
from taos.doctor_types import CheckResult, Status
from taos.journal import db
from taos.promotion.actions import PromotionParts
from taos.run import serve_ui_rpc
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.tailnet.whois import WhoisCache, socket_lookup
from taos.webactions.wiring import WebActions, WebParts, build_web_actions
from tests.fake_localapi import FakeLocalApi, fake_localapi, not_local, whois_body
from tests.integration.dashboard.actions_env import LOGIN, key, short_home
from tests.integration.dashboard.test_server import serving
from tests.integration.test_operator import FakeSource
from tests.integration.test_promote import NOW as SIGNAL_NOW
from tests.integration.test_promote import _signal  # pyright: ignore[reportPrivateUsage]

PROFILE = "demo"
PAPER = "demo-paper"
NOW = SIGNAL_NOW + timedelta(hours=6)
DASH = "dashboard:\n  auth: tailnet\n  operators: [alice@example.com]\n"
SHADOW = (
    "# profil shadow untuk uji U5\n"
    "mode: shadow  # mode sekarang\n"
    "equity_allocation: 300\n"
    "venues:\n  binance:\n    type: ccxt\n    exchange: binance\n    testnet: true\n"
    "risk:\n  allowlist:\n    binance: [BTC/USDT]\n" + DASH
)
PAPER_RUN = "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n" + DASH
ENV = "BINANCE_API_KEY=k-test-0000\nBINANCE_API_SECRET=s-test-0000\n"
__all__ = ["LOGIN", "NOW", "PAPER", "PROFILE", "Rig", "key", "rig"]


@dataclass
class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@dataclass
class Facts:
    privsep: Status = "ok"
    positions: int = 0
    calls: list[str] = field(default_factory=list[str])
    restarts: int = 0  # U4a `daemon-restart` (exit 75) yang diminta lewat web

    def restart(self) -> None:
        self.restarts += 1


@dataclass
class Rig:
    url: str
    paths: ProfilePaths
    runtime: TradingRuntime
    api: FakeLocalApi
    web: WebActions
    clock: Clock
    facts: Facts

    def post(self, name: str, body: dict[str, Any], **headers: str) -> httpx.Response:
        base = {"Origin": self.url, "X-TAOS-Action": "1"}
        return httpx.post(f"{self.url}/api/v1/profiles/{PROFILE}/actions/{name}", json=body,
                          headers={**base, **headers}, timeout=30)  # fmt: skip

    def get(self, path: str, **params: str) -> httpx.Response:
        return httpx.get(f"{self.url}/api/v1/profiles/{PROFILE}/{path}", params=params,
                         timeout=30)  # fmt: skip

    def promotion(self, **params: str) -> dict[str, Any]:
        """GET tanpa cache dashboard (tiap panggilan = evaluasi daemon baru)."""
        from taos.dashboard import api_u5  # noqa: PLC0415

        api_u5._cache.clear()  # pyright: ignore[reportPrivateUsage]
        response = self.get("promotion", **params)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def advance(self, seconds: float) -> None:
        """Jam maju dan daemon tetap merekonsiliasi (tiap 60 s di produksi): baris `ok` segar."""
        self.clock.advance(seconds)
        stamp = (self.clock.now - timedelta(seconds=5)).isoformat()
        self.trades("INSERT INTO reconciliations (id, venue, status, at) VALUES (?, 'binance',"
                    " 'ok', ?)", (f"r-{stamp}", stamp))  # fmt: skip

    def mode(self) -> str:
        return load_config(self.paths.config).mode

    def trades(self, sql: str, params: tuple[object, ...] = ()) -> None:
        with closing(db.open_database(self.paths.trades_db, "trades")) as conn:
            conn.execute(sql, params)

    def events(self) -> list[tuple[str, str | None]]:
        with closing(db.open_database(self.paths.state_db, "state")) as conn:
            rows = conn.execute("SELECT event, code FROM promotion_events ORDER BY rowid")
            return [(str(r[0]), r[1]) for r in rows.fetchall()]


def promote_body(n: int, **extra: object) -> dict[str, object]:
    body: dict[str, object] = {"idempotency_key": key(n), "confirm": PROFILE,
                               "target": "live_micro", "confirm_mode": "live_micro",
                               "paper_profile": PAPER}  # fmt: skip
    return {**body, **extra}


def seed_shadow(paths: ProfilePaths, *, days: int = 8) -> None:
    """Riwayat shadow yang lulus semua syarat CLI + rekonsiliasi segar (gerbang web)."""
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        conn.execute("INSERT INTO external_baselines (venue, recorded_at) VALUES ('binance', ?)",
                     ((NOW - timedelta(days=days)).isoformat(),))  # fmt: skip
        conn.execute("INSERT INTO reconciliations (id, venue, status, at) VALUES ('r1', 'binance',"
                     " 'ok', ?)", ((NOW - timedelta(seconds=30)).isoformat(),))  # fmt: skip
    _signal(PROFILE, "binance", "approved")
    _signal(PAPER, "paper", "approved")


def _profile(config: str) -> ProfilePaths:
    paths = init_profile(PROFILE).paths
    paths.config.write_text(config, encoding="utf-8")
    paths.env.write_text(ENV, encoding="utf-8")
    paths.env.chmod(0o600)
    init_profile(PAPER)
    return paths


@contextmanager
def rig(config: str = SHADOW, *, running: str | None = None, seeded: bool = True) -> Iterator[Rig]:
    with short_home(), ExitStack() as stack:
        paths = _profile(config)
        if seeded:
            seed_shadow(paths)
        runtime = build_paper_runtime(PROFILE, source=FakeSource(), with_cache=False,
                                      config=parse_config(PAPER_RUN))  # fmt: skip
        stack.callback(runtime.close)
        clock, facts = Clock(), Facts()
        parts = WebParts(promotion=PromotionParts(
            clock=clock,
            privsep=lambda _p: CheckResult("dashboard:privsep", facts.privsep, "test privsep"),
            positions=lambda: facts.positions,
        ), request_restart=facts.restart, environ={"INVOCATION_ID": "u5-test"})  # fmt: skip
        daemon_config = parse_config(running) if running else load_config(paths.config)
        web = build_web_actions(paths, daemon_config, runtime, stack, parts)
        assert serve_ui_rpc(paths, runtime, stack, lambda _l: None, web.handlers(), web.info)
        api = stack.enter_context(fake_localapi())
        api.set("127.0.0.1", whois_body(LOGIN))
        # Review U3 L2/L3 (integrasi-u3): socket tailscaled wajib milik pemiliknya, dan peer
        # loopback test dianggap peer tailnet (aslinya `local_peer` = tanpa aksi).
        lookup = socket_lookup(api.path, owner_uid=os.getuid())
        whois = WhoisCache(lookup, ttl_s=0.0, failure_ttl_s=0.0)
        url = stack.enter_context(serving(
            (PROFILE,), auth_mode="tailnet", trust_loopback=True, operators=(LOGIN,),
            whois=whois, privsep=PrivsepCache((PROFILE,), check=lambda _n: None),
            local_peer=not_local,
        ))  # fmt: skip
        yield Rig(url, profile_paths(PROFILE), runtime, api, web, clock, facts)


def utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
