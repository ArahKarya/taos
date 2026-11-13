"""Edge vs entry acak (Q1 §1, B64): apakah hasil strategi lebih baik dari kebetulan?

Sebuah hasil baru berarti bila kecil peluangnya muncul secara acak. Model nolnya "trader yang sama
tanpa informasi": setiap trade dipindah ke waktu masuk acak dengan simbol, arah, lama tahan, dan
biaya yang sama. Arah dipertahankan agar drift pasar tidak terbaca sebagai keahlian (long acak di
pasar naik juga untung). Statistiknya jumlah return per trade, jadi ukuran posisi (manajemen
risiko) tidak memengaruhi uji edge.

Setiap konfigurasi yang pernah dicoba untuk strategi ini menambah peluang menang karena kebetulan,
maka p dikoreksi Šidák: 1 - (1 - p)^percobaan. Trade searah yang berdempetan dihitung sebagai satu
episode (satu taruhan dipecah), dan sampel efektifnya jumlah episode.

Murni (tanpa I/O) dan deterministik: angka acak hanya dari `random.Random(seed).randrange`.
"""

import bisect
import hashlib
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Literal

__all__ = [
    "MAX_SEED",
    "MIN_EPISODES",
    "PriceSeries",
    "SigTrade",
    "Significance",
    "Status",
    "count_episodes",
    "default_seed",
    "sidak",
    "significance",
]

Side = Literal["long", "short"]
Status = Literal["insufficient", "strong", "suggestive", "random_like"]
MIN_EPISODES = 20
MIN_RUNS = 100
MAX_RUNS = 10_000
DEFAULT_RUNS = 1000
# Batas kerja (runs x trades): Monte Carlo bisa berjalan di proses daemon (evaluasi promosi) di Pi.
# Di atas batas, runs dikurangi (tidak di bawah MIN_RUNS) dan dicatat; trade tidak dibuang.
MAX_DRAWS = 2_000_000
# Anggaran nilai pool yang disimpan di memori (Decimal ~100 byte: ~50 MB). Pool di atasnya
# dihitung saat ditarik (`_LazyPool`): hasil identik, waktu tetap dibatasi MAX_DRAWS.
POOL_BUDGET = 500_000
MAX_SEED = 2**64 - 1  # `default_seed` = 8 byte; seed lebih besar tidak bisa dilaporkan ulang
STRONG = Decimal("0.01")
SUGGESTIVE = Decimal("0.05")
_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_CENT = Decimal("0.01")


@dataclass(frozen=True)
class SigTrade:
    symbol: str
    side: Side
    entry_at: datetime
    exit_at: datetime
    ret: Decimal  # return bersih per notional masuk, setelah biaya (0.012 = +1,2 %)
    cost: Decimal  # biaya pulang-pergi (fee + slippage) sebagai fraksi notional


@dataclass(frozen=True)
class PriceSeries:
    """Candle tertutup satu timeframe untuk satu simbol, urut naik, hanya periode yang dinilai."""

    opened_at: tuple[datetime, ...]
    close: tuple[Decimal, ...]


@dataclass(frozen=True)
class Significance:
    status: Status
    trades: int
    excluded: int
    episodes: int
    runs: int
    observed_pct: Decimal
    random_median_pct: Decimal
    random_p95_pct: Decimal
    p_value: Decimal | None
    trials: int
    p_adjusted: Decimal | None
    seed: int
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "trades": self.trades,
            "excluded": self.excluded,
            "episodes": self.episodes,
            "runs": self.runs,
            "observed_pct": _pct(self.observed_pct),
            "random_median_pct": _pct(self.random_median_pct),
            "random_p95_pct": _pct(self.random_p95_pct),
            "p_value": _prob(self.p_value),
            "trials": self.trials,
            "p_adjusted": _prob(self.p_adjusted),
            # Review M6: seed 64-bit > 2^53; sebagai angka JSON, JavaScript membulatkannya.
            "seed": str(self.seed),
            "notes": list(self.notes),
        }


def default_seed(strategy: str, version: str, start: str, end: str, trades: int) -> int:
    digest = hashlib.sha256(f"{strategy}|{version}|{start}|{end}|{trades}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def sidak(p_value: Decimal, trials: int) -> Decimal:
    """Peluang setidaknya satu dari `trials` konfigurasi acak sebaik ini."""
    if trials <= 1:
        return p_value
    return min(_ONE, max(_ZERO, _ONE - (_ONE - p_value) ** trials))


def count_episodes(trades: Sequence[SigTrade]) -> int:
    """Trade searah pada simbol sama yang masuk tak lama setelah trade sebelumnya keluar
    (jeda <= lama tahan trade sebelumnya) adalah kelanjutan taruhan yang sama."""
    last: dict[str, SigTrade] = {}
    episodes = 0
    for trade in sorted(trades, key=lambda t: t.entry_at):
        prev = last.get(trade.symbol)
        joined = (
            prev is not None
            and prev.side == trade.side
            and trade.entry_at - prev.exit_at <= prev.exit_at - prev.entry_at
        )
        if not joined:
            episodes += 1
        last[trade.symbol] = trade
    return episodes


def significance(  # noqa: PLR0913 - setelan keyword-only
    trades: Sequence[SigTrade],
    prices: Mapping[str, PriceSeries],
    *,
    runs: int = DEFAULT_RUNS,
    seed: int,
    trials: int = 1,
    pool_budget: int = POOL_BUDGET,
) -> Significance:
    if not MIN_RUNS <= runs <= MAX_RUNS:
        raise ValueError(f"runs must be between {MIN_RUNS} and {MAX_RUNS}")
    trials = max(1, trials)
    pools, costs, used = _pools(trades, prices, budget=pool_budget)
    requested = runs
    if used and runs * len(used) > MAX_DRAWS:
        runs = max(MIN_RUNS, MAX_DRAWS // len(used))
    excluded = len(trades) - len(used)
    episodes = count_episodes(used)
    observed = sum((t.ret for t in used), _ZERO)
    total_cost = sum(costs, _ZERO)
    sims = sorted(s - total_cost for s in _simulate(pools, runs, seed)) if used else [_ZERO] * runs
    p_value = Decimal(1 + sum(1 for s in sims if s >= observed)) / (runs + 1) if used else None
    p_adjusted = sidak(p_value, trials) if p_value is not None else None
    status = _status(episodes, p_adjusted)
    return Significance(
        status=status, trades=len(used), excluded=excluded, episodes=episodes, runs=runs,
        observed_pct=observed * _HUNDRED, random_median_pct=_median(sims) * _HUNDRED,
        random_p95_pct=sims[(95 * runs + 99) // 100 - 1] * _HUNDRED,
        p_value=p_value, trials=trials, p_adjusted=p_adjusted, seed=seed,
        notes=_notes(status, len(used), excluded, episodes, trials) + _reduced(requested, runs),
    )  # fmt: skip


# Review H1: satu tuple return mentah BERSAMA per (simbol, arah, lama tahan); biaya tiap trade
# disimpan terpisah. Karena biaya tetap per trade, total biaya dikurangkan sekali per simulasi:
# hasilnya sama dengan menarik dari pool (return - biaya), tetapi memori O(candle), bukan
# O(trade x candle).
class _LazyPool(Sequence[Decimal]):
    """Pool yang dihitung saat ditarik: nilai sama persis dengan `_raw_returns`, tanpa disimpan."""

    def __init__(self, close: tuple[Decimal, ...], side: Side, hold: int) -> None:
        self._close, self._side, self._hold = close, side, hold

    def __len__(self) -> int:
        return len(self._close) - self._hold

    def __getitem__(self, j: int) -> Decimal:  # type: ignore[override]
        raw = self._close[j + self._hold] / self._close[j] - _ONE
        return raw if self._side == "long" else -raw


type _Pool = tuple[Decimal, ...] | _LazyPool


def _pools(
    trades: Sequence[SigTrade], prices: Mapping[str, PriceSeries], *, budget: int = POOL_BUDGET
) -> tuple[list[_Pool], list[Decimal], list[SigTrade]]:
    cache: dict[tuple[str, Side, int], _Pool] = {}
    stored = 0
    pools: list[_Pool] = []
    costs: list[Decimal] = []
    used: list[SigTrade] = []
    for trade in trades:
        series = prices.get(trade.symbol)
        if series is None or not _covers(series, trade):
            continue
        hold = max(1, _index(series, trade.exit_at) - _index(series, trade.entry_at))
        if len(series.close) < hold + 2:
            continue
        key = (trade.symbol, trade.side, hold)
        if key not in cache:
            size = len(series.close) - hold
            if stored + size <= budget:
                cache[key] = _raw_returns(series.close, trade.side, hold)
                stored += size
            else:
                cache[key] = _LazyPool(series.close, trade.side, hold)
        pools.append(cache[key])
        costs.append(trade.cost)
        used.append(trade)
    return pools, costs, used


def _covers(series: PriceSeries, trade: SigTrade) -> bool:
    """Review M2: trade di luar rentang candle dikeluarkan; menjepit indeks ke tepi deret akan
    memalsukan lama tahannya (dan pool acaknya)."""
    opened = series.opened_at
    if len(opened) < 2 or trade.entry_at < opened[0]:
        return False
    return trade.exit_at < opened[-1] + (opened[-1] - opened[-2])


def _index(series: PriceSeries, at: datetime) -> int:
    return max(0, bisect.bisect_right(series.opened_at, at) - 1)


def _raw_returns(close: tuple[Decimal, ...], side: Side, hold: int) -> tuple[Decimal, ...]:
    out = tuple(close[j + hold] / close[j] - _ONE for j in range(len(close) - hold))
    return out if side == "long" else tuple(-r for r in out)


def _simulate(pools: Sequence[_Pool], runs: int, seed: int) -> list[Decimal]:
    rng = random.Random(seed)  # noqa: S311 - simulasi statistik, bukan kriptografi
    return [sum((pool[rng.randrange(len(pool))] for pool in pools), _ZERO) for _ in range(runs)]


def _median(values: Sequence[Decimal]) -> Decimal:
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _status(episodes: int, p_adjusted: Decimal | None) -> Status:
    if episodes < MIN_EPISODES or p_adjusted is None:
        return "insufficient"
    if p_adjusted < STRONG:
        return "strong"
    return "suggestive" if p_adjusted < SUGGESTIVE else "random_like"


def _notes(status: Status, used: int, excluded: int, episodes: int, trials: int) -> tuple[str, ...]:
    notes: list[str] = []
    if status == "insufficient":
        notes.append(
            f"fewer than {MIN_EPISODES} independent episodes; the result is not evidence either way"
        )
    if episodes * 2 < used:
        notes.append(
            "many trades repeat the same market move; the effective sample is the episode count"
        )
    if trials > 1:
        notes.append(f"p adjusted for {trials} configurations tried for this strategy")
    if excluded:
        notes.append(f"{excluded} trades excluded (not enough candles)")
    return tuple(notes)


def _reduced(requested: int, runs: int) -> tuple[str, ...]:
    if runs >= requested:
        return ()
    return (f"runs reduced from {requested} to {runs} to bound the work",)


def _pct(value: Decimal) -> str:
    return format(value.quantize(_CENT, rounding=ROUND_HALF_EVEN), "f")


def _prob(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == 0:
        return "0"
    exponent = value.adjusted() - 3  # 4 angka penting
    return format(value.quantize(Decimal(1).scaleb(exponent), rounding=ROUND_HALF_EVEN), "f")
