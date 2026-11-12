/**
 * UI text of U5 mode promotion (Indonesian). Checklist items are translated by their stable
 * `id` (the server's English label is the fallback); `doctor:<name>` items get a generic line
 * with the doctor check's name.
 */
import { fmt } from "./index";

export const u5 = {
  title: "Promosi mode",
  back: "← Sistem",
  pane: {
    mode: "Mode profil",
    next: "Langkah berikutnya",
    checklist: "Checklist promosi",
    stage: "Tahap promosi",
    demote: "Turunkan mode",
    comparison: "Banding dengan paper",
    evaluation: "Evaluasi per strategi",
    options: "Opsi evaluasi",
    history: "Riwayat promosi",
    warnings: "Peringatan",
  },
  mode: {
    current: "config.yaml",
    running: "daemon berjalan",
    unknown: "tidak diketahui",
    restartTitle: "RESTART DIBUTUHKAN",
    restart: "Mode di config.yaml ({current}) berbeda dari mode daemon yang berjalan ({running}). Mode baru baru berlaku setelah daemon di-restart; promosi lain ditolak sampai itu.",
    restartLink: "Restart daemon di Pengaturan →",
    realMoney: "UANG SUNGGUHAN",
    liveNote: "Mode {mode}: order sungguhan ke venue dengan uang sungguhan.",
  },
  next: {
    none: "Tidak ada mode lebih tinggi untuk profil ini.",
    target: "mode tujuan",
    where: "berlaku di",
    here: "profil ini (baris mode: di config.yaml)",
    newProfile: "PROFIL BARU (lewat CLI)",
    newProfileNote: "Langkah ini butuh profil baru dengan journal bersih: tidak bisa dari web. Ikuti panduan CLI di bawah.",
    ready: "SIAP",
    notReady: "BELUM SIAP",
    blocked: "Tertahan oleh: {items}",
    delay: "Promosi ke mode live ditahap dulu: masa tenang {cool} lalu jendela commit {window}. Semua item dievaluasi ulang saat commit.",
    promote: "Promosikan ke {mode}…",
    guidance: "Panduan CLI",
    cliHint: "Dari shell: taos profile promote --profile {profile}",
  },
  check: {
    pass: " OK ",
    fail: "FAIL",
    unknown: " ?? ",
    value: "nilai",
    threshold: "syarat",
    source: { cli: "CLI", web: "web" } as Record<string, string>,
    unknownNote: "?? = tidak bisa ditentukan; dihitung TIDAK lulus.",
    empty: "Tidak ada item checklist untuk mode ini.",
    noOverride: "Tidak ada jalan pintas dari web: semua item harus lulus.",
    labels: {
      days_running: "hari berjalan (paper)",
      closed_trades: "trade tertutup",
      days_in_shadow: "hari di shadow",
      clean_reconciliation: "rekonsiliasi bersih 7 hari",
      compared_with_paper: "dibandingkan dengan profil paper",
      behaves_like_paper: "perilaku sama dengan paper",
      shadow_history: "riwayat shadow (testnet HL: tidak wajib)",
      kill_switch_off: "kill switch mati",
      reconciliation_healthy: "rekonsiliasi sehat sekarang",
      no_pending_tx_fees: "tak ada fee transaksi tertunda",
      privilege_separation: "dashboard dipisah haknya",
      no_restart_pending: "tak ada restart tertunda",
      target_config_valid: "config mode tujuan valid",
      config_readable: "config.yaml terbaca",
      no_recent_loosening: "tak ada pelonggaran dalam 24 jam (ditulis atau ditahan)",
    } as Record<string, string>,
    doctor: "doctor: {name}",
  },
  reason: {
    daemon_down: "Daemon tidak berjalan: checklist tidak bisa dievaluasi.",
    daemon_no_ui_socket: "Daemon belum punya socket UI (rpc-ui.sock): restart taos run.",
    daemon_actions_off: "Config daemon tidak mengizinkan aksi web: checklist tidak dievaluasi dari web.",
    daemon_too_old: "Daemon terlalu lama (belum mengenal ui.promotion): perbarui dan restart taos run.",
    evaluation_failed: "Evaluator CLI gagal (mis. profil paper tidak punya journal). Lihat panduan.",
  } as Record<string, string>,
  reasonFallback: "Tidak dievaluasi ({code}).",
  options: {
    paper: "profil paper pembanding",
    script: "profil script pembanding",
    baselines: "hitung buy & hold (daemon mengambil data pasar)",
    apply: "Evaluasi ulang",
    badName: "Nama profil: huruf kecil, angka, - atau _ (maks 64).",
    note: "Sama dengan --paper / --script-profile / --baselines di CLI.",
  },
  comparison: {
    matched: "sinyal cocok",
    agree: "setuju",
    pct: "kesepakatan",
    disagreements: "berbeda",
    onlyProfile: "hanya di profil ini",
    onlyPaper: "hanya di paper",
    none: "Belum dibandingkan: isi profil paper pembanding.",
  },
  evaluation: {
    period: "{since} s.d. {until}",
    cols: { name: "strategi", ret: "return", dd: "max DD", sharpe: "sharpe", trades: "trade", cost: "biaya LLM", script: "script", bh: "buy & hold" },
    infoOnly: "Informasi saja (FR-EVAL-04): peringatan tidak mengubah status siap.",
    none: "Tidak ada evaluasi strategi.",
  },
  stage: {
    none: "Tidak ada tahap aktif.",
    states: { cooling_off: "MASA TENANG", ready: "SIAP COMMIT", expired: "KEDALUWARSA" } as Record<string, string>,
    cooling: "Commit bisa dalam {t}",
    window: "Jendela commit tutup dalam {t}",
    expired: "Jendela commit lewat. Batalkan lalu mulai lagi.",
    by: "ditahap oleh {who} · {at} WIB",
    commit: "Commit ke {mode}…",
    cancel: "Batalkan tahap…",
    heldCooling: "masa tenang masih berjalan ({t})",
    heldExpired: "jendela commit sudah lewat",
  },
  demote: {
    none: "Tidak ada mode lebih rendah yang boleh dari web.",
    button: "Turunkan ke {mode}…",
    note: "Menurunkan risiko: tanpa masa tenang, tidak diblok kill switch/rekonsiliasi. Ditolak bila masih ada posisi terbuka (tutup dulu dengan panic). Pelonggaran setelan yang sedang ditahan TIDAK dibatalkan atau dipercepat.",
    pending: "{n} pelonggaran setelan tetap ditahan dengan waktu jatuh temponya (demosi bukan jalan pintas).",
  },
  dialog: {
    titlePromote: "PROMOSI · {from} → {to}",
    titleCommit: "COMMIT PROMOSI · {from} → {to}",
    titleCancel: "BATALKAN TAHAP PROMOSI",
    titleDemote: "TURUNKAN MODE · {from} → {to}",
    effectPromote: "Promosi ditahap (config.yaml belum berubah). Setelah masa tenang {cool} Anda harus commit dalam {window}; semua item dievaluasi ulang saat commit.",
    effectCommit: "Baris mode: di config.yaml menjadi {to} (cadangan disimpan). Daemon tetap di {from} sampai di-restart; setelah restart profil ini mengirim order SUNGGUHAN.",
    effectCancel: "Tahap {id} dibatalkan; config.yaml tidak berubah.",
    effectDemote: "Baris mode: di config.yaml menjadi {to}; tahap aktif dibatalkan. Berlaku setelah restart daemon.",
    target: "mode tujuan",
    from: "mode sekarang",
    paper: "pembanding paper",
    stage: "tahap",
    confirmPromote: "Tahap promosi",
    confirmCommit: "Commit promosi",
    confirmCancel: "Batalkan tahap",
    confirmDemote: "Turunkan mode",
    stagedLine: "Commit bisa mulai {at} WIB (sekitar {t} lagi).",
  },
  history: {
    empty: "Belum ada promosi tercatat (promosi sebelum U5 tidak tercatat).",
    more: "Muat lagi",
    unavailable: "Riwayat belum tersedia (state.db belum dimigrasi ke 0017).",
    events: { staged: "TAHAP", cancelled: "BATAL", applied: "TULIS", demoted: "TURUN", refused: "TOLAK", failed: "GAGAL" } as Record<string, string>,
    failed: "item gagal: {items}",
    by: "{actor} · {source}",
  },
  system: {
    pane: "Promosi mode",
    open: "Buka promosi →",
    next: "berikutnya {mode}",
    none: "tidak ada mode lebih tinggi",
    staged: "tahap aktif",
  },
};

/** Checklist item label by id; `doctor:<name>` generic; else the server's label. */
export function checkLabel(id: string, serverLabel: string): string {
  const known = u5.check.labels[id];
  if (known) return known;
  if (id.startsWith("doctor:")) return fmt(u5.check.doctor, { name: id.slice("doctor:".length) });
  return serverLabel || id;
}

export function reasonText(code: string | null | undefined): string {
  const c = code ?? "unknown";
  return u5.reason[c] ?? fmt(u5.reasonFallback, { code: c });
}
