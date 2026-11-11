"""PRD 8.3 butir 4: selisih rekonsiliasi non-dust yang tidak selesai dalam 5 menit -> kill switch.

R5 sudah menolak order pembuka selama ada mismatch; pemicu ini menambahkan kunci yang hanya bisa
dibuka operator (dan membatalkan order pembuka yang masih aktif lewat KillSwitchMonitor), supaya
selisih yang dibiarkan tidak diam-diam menjadi keadaan normal.

Episode dihitung dari baris `reconciliations` (sudah persisten, jadi tahan restart):
- mulai di mismatch pertama setelah hasil `ok`/`dust_only` terakhir; `ok` dan `dust_only` menutup
  episode (dust tidak pernah memicu);
- `error` tidak membuka maupun menutup episode: rekonsiliasi gagal tidak membuktikan apa pun,
  tetapi episode yang sudah terbuka tetap dinilai, jadi rentetan error tidak menahan kill;
- resume operator (kill switch global dimatikan) membuka jendela baru: hanya mismatch yang diamati
  SETELAH resume yang dihitung, sehingga operator mendapat `kill_after` penuh untuk memperbaikinya
  sebelum terkunci lagi (sejalan dengan `loss_limits`: resume operator tidak langsung ditimpa).

Dinilai setelah putaran `mismatch` atau `error`; tanpa mismatch yang tercatat tidak ada episode.
Episode dari sebelum restart ikut dihitung: mismatch pertama yang teramati setelah restart bisa
langsung memicu bila episodenya sudah lebih tua dari `kill_after`.
"""

import logging
from datetime import datetime, timedelta

from taos.oms.journal import OmsJournal
from taos.risk.killswitch import KillSwitchStore

_log = logging.getLogger("taos.oms")
RECONCILE_KILL_AFTER_S = 300
RECONCILE_KILL_TRIGGER = "reconcile:unresolved"


def enforce_reconcile_timeout(  # noqa: PLR0913 - status OMS yang dibutuhkan, keyword-only
    journal: OmsJournal,
    killswitch: KillSwitchStore,
    *,
    venue: str,
    now: datetime,
    kill_after: timedelta,
    actor: str,
) -> bool:
    """Aktifkan kill switch bila episode mismatch venue ini sudah >= `kill_after`."""
    if killswitch.state().global_mode is not None:
        return False  # sudah aktif: jangan menumpuk event (dan jangan menurunkan panic)
    started = mismatch_since(journal, venue)
    if started is None or now - started < kill_after:
        return False
    _log.error(
        "reconciliation mismatch on %s unresolved since %s; kill switch on",
        venue,
        started.isoformat(),
    )
    killswitch.activate(mode="kill", trigger=RECONCILE_KILL_TRIGGER, actor=actor)
    return True


def mismatch_since(journal: OmsJournal, venue: str) -> datetime | None:
    """Waktu mismatch pertama episode yang sedang terbuka, atau None."""
    # Urutan di dalam tabel memakai rowid (append-only): dua baris bisa ber-`at` sama. Resume
    # dibandingkan lewat waktu (tabel lain); mismatch pada detik resume dihitung sesudahnya.
    row = journal.connection.execute(
        "SELECT MIN(at) FROM reconciliations WHERE venue = ? AND status = 'mismatch'"
        " AND rowid > COALESCE((SELECT MAX(rowid) FROM reconciliations"
        "  WHERE venue = ? AND status IN ('ok', 'dust_only')), 0)"
        " AND at >= COALESCE((SELECT MAX(at) FROM kill_switch_events WHERE scope = 'global'"
        "  AND action = 'off' AND actor LIKE 'operator%'), '')",
        (venue, venue),
    ).fetchone()
    return datetime.fromisoformat(str(row[0])) if row and row[0] is not None else None
