"""Alat bantu test papan shadow/live (B57): profil Binance testnet palsu + penjelajah graf."""

import gc
import os
import threading
import types
from collections.abc import Iterator
from decimal import Decimal

from taos.config.profile import ProfilePaths, init_profile
from taos.live_runtime import build_live_runtime
from taos.runtime import TradingRuntime
from tests.integration.test_operator import FakeSource
from tests.integration.venues.fake_binance import FakeBinance

PROFILE = "live"
VENUE_KEY = "venue-key-SENTINEL-1111"
VENUE_SECRET = "venue-secret-SENTINEL-2222"
LLM_KEY = "sk-ant-llm-SENTINEL-3333"
TELEGRAM = "123456:telegram-SENTINEL-4444"
VENUE_SECRETS = (VENUE_KEY, VENUE_SECRET, TELEGRAM)
CONFIG = """mode: {mode}
equity_allocation: 300
venues:
  binance:
    type: ccxt
    exchange: binance
    testnet: true
risk:
  allowlist:
    binance: [BTC/USDT, ETH/USDT]
pipeline:
  workers: 1
{extra}"""
ENV = (
    f"BINANCE_API_KEY={VENUE_KEY}\nBINANCE_API_SECRET={VENUE_SECRET}\n"
    f"ANTHROPIC_API_KEY={LLM_KEY}\nTELEGRAM_BOT_TOKEN={TELEGRAM}\n"
)
# Modul yang objeknya tidak boleh terjangkau dari pekerja papan: jalur order, risk, signer.
FORBIDDEN_MODULES = ("taos.venues", "taos.signer", "taos.risk", "taos.oms.oms", "taos.oms.guardian")
_ATOMS = (str, bytes, int, float, bool, Decimal, type(None))


def live_profile(mode: str = "shadow", extra: str = "") -> ProfilePaths:
    paths = init_profile(PROFILE).paths
    paths.config.write_text(CONFIG.format(mode=mode, extra=extra), encoding="utf-8")
    paths.env.write_text(ENV, encoding="utf-8")
    os.chmod(paths.env, 0o600)
    return paths


class Source(FakeSource):
    venue = "binance"


def live_runtime(fake: FakeBinance | None = None) -> TradingRuntime:
    client = fake or FakeBinance(usdt="10000")
    runtime, _note = build_live_runtime(
        PROFILE, client_factory=lambda _c, _s: client, source=Source(), with_cache=False
    )
    return runtime


def reachable(*roots: object) -> Iterator[object]:
    """Semua objek yang bisa dicapai dari `roots` lewat atribut, isi wadah, dan closure.

    `__globals__` fungsi, modul, dan kelas tidak diikuti: yang dicari adalah referensi yang
    benar-benar dipegang pekerja, bukan segala sesuatu yang bisa diimpor."""
    seen: set[int] = set()
    stack = list(roots)
    while stack:
        obj = stack.pop()
        if id(obj) in seen or isinstance(obj, (type, types.ModuleType)):
            continue
        seen.add(id(obj))
        yield obj
        if isinstance(obj, _ATOMS):
            continue
        stack.extend(_children(obj))


def _children(obj: object) -> list[object]:
    if isinstance(obj, types.FunctionType):
        cells = [c.cell_contents for c in obj.__closure__ or () if _filled(c)]
        return [*cells, *(obj.__defaults__ or ()), *(obj.__kwdefaults__ or {}).values()]
    if isinstance(obj, types.MethodType):
        return [obj.__self__, obj.__func__]
    if isinstance(obj, (threading.Thread, types.FrameType, types.CodeType)):
        return []
    return list(gc.get_referents(obj))


def _filled(cell: types.CellType) -> bool:
    try:
        cell.cell_contents  # noqa: B018 - sel kosong melempar ValueError
    except ValueError:
        return False
    return True


def forbidden_reach(*roots: object, extra: tuple[type, ...] = ()) -> list[str]:
    """Nama tipe/nilai terlarang yang terjangkau dari `roots` (kosong = terisolasi)."""
    found: list[str] = []
    for obj in reachable(*roots):
        module = type(obj).__module__
        if module.startswith(FORBIDDEN_MODULES) or isinstance(obj, extra):
            found.append(f"{module}.{type(obj).__name__}")
        elif isinstance(obj, str) and obj in VENUE_SECRETS:
            found.append("venue secret value")
        elif type(obj).__name__ in {"TradingRuntime", "Oms", "StopGuardian", "TradingContext"}:
            found.append(f"{module}.{type(obj).__name__}")
    return sorted(set(found))
