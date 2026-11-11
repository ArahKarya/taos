"""Eksekusi run harness (F8): data dipotong per periode, opsional paralel lewat satu pool proses.

Setiap run hanya menerima candle yang sudah tutup pada akhir periodenya (`slice_data`): penjaga
struktural terhadap lookahead, terlepas dari aturan candle tertutup di mesin backtest.

Dengan `jobs > 1`, data dikirim SEKALI ke setiap proses lewat initializer, dan pool yang sama
dipakai ulang untuk semua jendela; tugas hanya membawa strategi dan opsi. `map` menjaga urutan,
jadi hasilnya identik dengan eksekusi berurutan.
"""

import multiprocessing
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from types import TracebackType

from taos.backtest.engine import run_backtest
from taos.backtest.harness_select import HarnessError
from taos.backtest.results import BacktestData, BacktestOptions, BacktestResult
from taos.config.schema import TaosConfig
from taos.domain.types import Candle
from taos.marketdata.source import timeframe_delta
from taos.skills.loader import Strategy

__all__ = ["MAX_JOBS", "RunFn", "Runner", "slice_data"]

MAX_JOBS = 32
RunFn = Callable[[Strategy, TaosConfig, BacktestData, BacktestOptions], BacktestResult]
_Task = tuple[Strategy, TaosConfig, BacktestOptions]
# Status proses pekerja: data lengkap (dari initializer) dan potongan per akhir periode.
_WORKER: dict[str, BacktestData] = {}
_SLICES: dict[datetime, BacktestData] = {}
_DATA_KEY = "data"


def slice_data(data: BacktestData, end: datetime) -> BacktestData:
    """Hanya candle yang sudah tutup pada `end`."""
    candles = {
        key: tuple(c for c in series if closes_at(c) <= end) for key, series in data.candles.items()
    }
    return BacktestData(candles, data.rules)


def closes_at(candle: Candle) -> datetime:
    return candle.open_time + timeframe_delta(candle.timeframe)


def _init_worker(data: BacktestData) -> None:
    _WORKER[_DATA_KEY] = data
    _SLICES.clear()


def _worker_run(task: _Task) -> BacktestResult:
    strategy, config, options = task
    sliced = _SLICES.get(options.end)
    if sliced is None:
        sliced = slice_data(_WORKER[_DATA_KEY], options.end)
        _SLICES[options.end] = sliced
    return run_backtest(strategy, config, sliced, options)


class Runner:
    """Konteks eksekusi untuk satu sweep atau walk-forward."""

    def __init__(self, data: BacktestData, *, jobs: int = 1, run: RunFn = run_backtest) -> None:
        if not 1 <= jobs <= MAX_JOBS:
            raise HarnessError(f"--jobs must be between 1 and {MAX_JOBS}")
        self._data = data
        self._jobs = jobs
        self._run = run
        self._pool: ProcessPoolExecutor | None = None

    def __enter__(self) -> "Runner":
        # Fungsi run pengganti (test) tidak bisa dikirim ke proses lain: tetap berurutan.
        if self._jobs > 1 and self._run is run_backtest:
            # spawn: proses anak bersih (tanpa thread/handle warisan).
            self._pool = ProcessPoolExecutor(
                max_workers=self._jobs,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_init_worker,
                initargs=(self._data,),
            )
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._pool is not None:
            self._pool.shutdown()
            self._pool = None

    def batch(
        self, strategies: Sequence[Strategy], config: TaosConfig, options: BacktestOptions
    ) -> list[BacktestResult]:
        """Satu run per strategi, urutan masukan, semuanya atas periode `options`."""
        if self._pool is None or len(strategies) == 1:
            sliced = slice_data(self._data, options.end)
            return [self._run(s, config, sliced, options) for s in strategies]
        return list(self._pool.map(_worker_run, [(s, config, options) for s in strategies]))
