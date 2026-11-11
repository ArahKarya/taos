"""Model tampilan dashboard: immutable, semua angka sudah berupa teks dari `Decimal`."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class KillView:
    global_mode: str | None
    venues: dict[str, str]


@dataclass(frozen=True)
class VenueView:
    name: str
    type: str
    market: str
    exchange: str
    testnet: bool


@dataclass(frozen=True)
class PositionView:
    venue: str
    symbol: str
    side: str
    qty: str
    avg_entry: str
    stop: str
    stop_mode: str
    leverage: str
    liquidation_price: str
    margin: str
    realized_pnl: str


@dataclass(frozen=True)
class OrderView:
    venue: str
    symbol: str
    role: str
    side: str
    type: str
    status: str
    qty: str
    filled_qty: str
    price: str
    created_at: str


@dataclass(frozen=True)
class SignalView:
    at: str
    strategy: str
    venue: str
    symbol: str
    direction: str
    rationale: str
    decision: str
    failed_check: str
    reason: str


@dataclass(frozen=True)
class ReconciliationView:
    venue: str
    status: str
    at: str
    diffs: int


@dataclass(frozen=True)
class StrategyView:
    name: str
    status: str
    version: str
    timeframe: str
    symbols: str


@dataclass(frozen=True)
class BoardRunView:
    id: str
    name: str
    trigger: str
    status: str
    age: str
    tasks: str  # ringkasan jumlah per status, mis. "2 done, 1 failed"


@dataclass(frozen=True)
class BoardTaskView:
    run_id: str
    key: str
    kind: str
    status: str
    attempts: str  # "percobaan/maksimum"
    error: str


@dataclass(frozen=True)
class BreakerView:
    kind: str
    state: str
    until: str


@dataclass(frozen=True)
class BoardView:
    """Papan pipeline (B49). `available` False = state.db/tabel papan belum ada atau tak terbaca;
    `note` menjelaskannya di dalam bagian ini, tanpa menjadikan seluruh profil kotak error."""

    available: bool = False
    note: str = "belum ada"
    runs: tuple[BoardRunView, ...] = ()
    tasks: tuple[BoardTaskView, ...] = ()
    breakers: tuple[BreakerView, ...] = ()
    proposal: str = ""
    proposal_run: str = ""
    proposal_at: str = ""
    proposal_label: str = ""


@dataclass(frozen=True)
class ProfileView:
    """Satu profil. `error` terisi berarti data tidak bisa dibaca dan bagian lain kosong."""

    name: str
    error: str = ""
    mode: str = ""
    base_currency: str = ""
    venues: tuple[VenueView, ...] = ()
    pid: int | None = None
    kill: KillView = field(default_factory=lambda: KillView(None, {}))
    equity: str = "-"
    pnl_today: str = "-"
    drawdown_pct: str = "-"
    positions: tuple[PositionView, ...] = ()
    orders: tuple[OrderView, ...] = ()
    signals: tuple[SignalView, ...] = ()
    reconciliations: tuple[ReconciliationView, ...] = ()
    strategies: tuple[StrategyView, ...] = ()
    strategy_errors: int = 0
    llm_cost_today: str = "-"
    llm_budget: str = "-"
    notices: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    board: BoardView = field(default_factory=BoardView)
