"""FR-RISK-06: kill switch otomatis saat rugi harian (R15) atau drawdown (R16) tersentuh (#85).

Risk Engine hanya menilai R15/R16 ketika sebuah order dievaluasi. Tanpa pemeriksaan ini, harga
yang jatuh tanpa order baru tidak pernah mengaktifkan kill switch dan operator tidak diberi tahu.
Dipanggil setiap snapshot PnL (PnlRecorder, 60 s) di bawah lock OMS.
"""

import logging
from datetime import datetime
from decimal import Decimal

from taos.config.schema import RiskConfig
from taos.oms.journal import OmsJournal
from taos.risk.killswitch import KillSwitchStore

_log = logging.getLogger("taos.oms")
_HUNDRED = Decimal(100)


def enforce_loss_limits(  # noqa: PLR0913 - status OMS yang dibutuhkan, actor keyword-only
    journal: OmsJournal,
    killswitch: KillSwitchStore,
    config: RiskConfig,
    now: datetime,
    equity: Decimal,
    *,
    actor: str,
) -> str | None:
    """Aktifkan kill switch bila batas tersentuh; mengembalikan pemicunya, atau None."""
    if killswitch.state().global_mode is not None:
        return None  # sudah aktif: jangan menumpuk event (dan jangan menurunkan panic)
    start, peak = journal.day_start_and_peak(now)
    checks = (("R15", start, config.daily_loss_pct), ("R16", peak, config.max_drawdown_pct))
    for trigger, reference, limit in checks:
        if reference is None or reference <= 0:
            continue
        loss_pct = (reference - equity) / reference * _HUNDRED
        if loss_pct >= limit:  # "tersentuh" (PRD 8.3): tepat di batas juga memicu
            _log.error("%s limit %s%% reached (%s%%); kill switch on", trigger, limit,
                       round(loss_pct, 2))  # fmt: skip
            killswitch.activate(mode="kill", trigger=trigger, actor=actor)
            return trigger
    return None
