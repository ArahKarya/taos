"""FR-RISK-06: kill switch otomatis saat rugi harian (R15) atau drawdown (R16) tersentuh (#85).

Risk Engine hanya menilai R15/R16 ketika sebuah order dievaluasi. Tanpa pemeriksaan ini, harga
yang jatuh tanpa order baru tidak pernah mengaktifkan kill switch dan operator tidak diberi tahu.
Dipanggil setiap snapshot PnL (PnlRecorder, 60 s) di bawah lock OMS.
"""

import logging
from datetime import datetime
from decimal import Decimal

from taos.config.schema import RiskConfig
from taos.oms.journal import WIB, OmsJournal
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
    if _operator_resumed_today(journal, now):
        # Operator sudah me-resume hari ini dengan sadar: jangan aktifkan ulang tiap 60 detik
        # (ia butuh jendela kerja manual). Order pembuka tetap ditolak R15/R16 oleh Risk Engine,
        # dan pemeriksaan ini aktif lagi mulai 00:00 WIB (review #86, M1).
        return None
    start, peak = journal.day_start_and_peak(now)
    checks = (("R15", start, config.daily_loss_pct), ("R16", peak, config.max_drawdown_pct))
    for trigger, reference, limit in checks:
        if reference is None or reference <= 0:
            continue
        loss_pct = (reference - equity) / reference * _HUNDRED
        if loss_pct >= limit:  # "tersentuh" (PRD 8.3): tepat di batas juga memicu
            _log.error("%s limit %s%% reached (%s%%); kill switch on", trigger, limit, loss_pct)
            killswitch.activate(mode="kill", trigger=trigger, actor=actor)
            return trigger
    return None


def _operator_resumed_today(journal: OmsJournal, now: datetime) -> bool:
    local = now + WIB
    day_start = (local.replace(hour=0, minute=0, second=0, microsecond=0) - WIB).isoformat()
    row = journal.connection.execute(
        "SELECT 1 FROM kill_switch_events WHERE scope = 'global' AND action = 'off'"
        " AND actor LIKE 'operator%' AND at >= ? LIMIT 1",
        (day_start,),
    ).fetchone()
    return row is not None
