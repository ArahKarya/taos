/**
 * Server codes of U4 (settings, keys, restart, strategy editor) and U5 (promotion), in
 * Indonesian. Merged into the U3 tables (`u3.outcome`, `u3.refused`, `u3.errors`) so every
 * answer goes through the same `outcomeText` / `errorText` with its generic fallback.
 * No imports here: u3.ts spreads these objects.
 */

/** `action:result_code` of a successful action. */
export const OUTCOMES_U45: Record<string, string> = {
  "settings-apply:applied": "Perubahan ditulis ke config.yaml. Berlaku setelah restart daemon.",
  "settings-apply:staged": "Pelonggaran ditahan 30 menit (mode live); belum ada yang ditulis.",
  "settings-apply:applied_and_staged": "Pengetatan/netral ditulis; pelonggaran ditahan 30 menit. Berlaku setelah restart daemon.",
  "settings-apply:no_change": "Tidak ada yang berubah (nilai sama dengan berkas).",
  "settings-cancel:cancelled": "Perubahan tertunda dibatalkan.",
  "secret-set:secret_set": "Kunci disimpan di .env. Berlaku setelah restart daemon.",
  "secret-unset:secret_unset": "Kunci dihapus dari .env. Berlaku setelah restart daemon.",
  "secret-unset:not_set": "Kunci ini memang belum terisi; tidak ada yang berubah.",
  "daemon-restart:restarting": "Daemon berhenti dan dijalankan ulang oleh systemd (sekitar 16 detik).",
  "strategy-save:saved": "Draft disimpan ke SKILL.md.",
  "strategy-save:staged": "Disimpan sebagai versi bertahap; berkas yang berjalan TIDAK berubah sampai diaktifkan.",
  "strategy-create:created": "Strategi baru dibuat sebagai draft.",
  "strategy-activate:activated": "Strategi diaktifkan. Berjalan setelah restart daemon.",
  "strategy-archive:archived": "Strategi diarsipkan; berhenti di tick berikutnya.",
  "strategy-restore:restored": "Strategi dipulihkan dari arsip.",
  "promote:staged": "Promosi ditahap. Masa tenang berjalan; commit setelah masa tenang selesai.",
  "promote-commit:applied": "Mode baru ditulis ke config.yaml. Berlaku setelah restart daemon.",
  "promote-cancel:cancelled": "Tahap promosi dibatalkan.",
  "demote:demoted": "Mode diturunkan di config.yaml. Berlaku setelah restart daemon.",
};

/** `result_code` of a `409 refused`. */
export const REFUSED_U45: Record<string, string> = {
  // U4a
  stale_base: "config.yaml berubah sejak dimuat. Muat ulang; perubahan Anda tetap disimpan untuk ditinjau lagi.",
  config_invalid: "Config hasil perubahan tidak valid; tidak ada yang ditulis.",
  not_staged: "Perubahan tertunda ini sudah diterapkan, dibatalkan, atau tidak dikenal.",
  not_supervised: "Daemon tidak berjalan di bawah systemd: restart harus dari shell.",
  secrets_invalid: "Kunci yang dibutuhkan config tidak lengkap/valid di .env; restart ditolak.",
  restart_pending: "Restart sudah tertunda; tunggu daemon kembali.",
  symlink_refused: "Berkas berupa symlink; ditolak demi keamanan.",
  // U4b
  base_changed: "Berkas berubah sejak dimuat. Muat ulang dan gabungkan perubahan Anda.",
  overrides_loosen: "Override risiko strategi akan melonggarkan batas profil; ditolak.",
  sha_mismatch: "Teks berubah sejak ditinjau (sha256 berbeda); tinjau lagi.",
  archived: "Strategi diarsipkan: pulihkan ke draft dulu.",
  already_active: "Teks ini sudah aktif; tidak ada yang berubah.",
  already_archived: "Strategi sudah diarsipkan.",
  not_archived: "Hanya strategi yang diarsipkan yang bisa dipulihkan.",
  validation_failed: "Validasi strategi gagal di daemon; perbaiki galat yang ditandai.",
  invalid_strategy: "Strategi tidak bisa dibaca (galat parse).",
  status_changed: "Status hanya berubah lewat aktivasi/jeda/arsip/pulihkan; kembalikan baris status.",
  created_by_changed: "created_by tidak boleh diubah.",
  unknown_strategy: "Strategi tidak dikenal.",
  unknown_version: "Versi tidak dikenal.",
  unknown_template: "Template tidak dikenal.",
  exists: "Folder strategi dengan nama itu sudah ada.",
  too_large: "Isi lebih dari 20.000 byte.",
  contains_secret: "Isi tampak berisi kunci/token; ditolak.",
  not_regular_file: "SKILL.md bukan berkas biasa; ditolak.",
  // U5
  target_mismatch: "Mode tujuan tidak sama dengan langkah berikutnya yang dievaluasi.",
  no_promotion: "Tidak ada mode yang lebih tinggi untuk profil ini.",
  new_profile_required: "Langkah berikut butuh profil baru (lewat CLI); tidak bisa di profil ini.",
  kill_switch_active: "Kill switch aktif; promosi ditolak.",
  reconciliation_unhealthy: "Rekonsiliasi belum sehat; promosi ditolak.",
  tx_fees_pending: "Masih ada fee transaksi yang belum dibukukan; promosi ditolak.",
  privsep_missing: "Dashboard belum dipisah haknya dari daemon; promosi ditolak.",
  not_ready: "Checklist belum lulus semua; promosi ditolak.",
  already_staged: "Sudah ada tahap promosi aktif untuk profil ini.",
  cool_off: "Masa tenang masih berjalan; commit belum boleh.",
  stage_expired: "Jendela commit sudah lewat; tahap kedaluwarsa. Mulai lagi.",
  stage_not_found: "Tahap promosi tidak ditemukan.",
  stage_not_pending: "Tahap promosi sudah selesai atau dibatalkan.",
  not_demotable: "Mode tujuan penurunan tidak diizinkan.",
  recent_loosening: "Ada pelonggaran setelan dalam 24 jam terakhir (atau masih ditahan); promosi baru boleh 24 jam setelahnya.",
  venue_key_live_cli_only: "Kunci API venue tidak bisa diubah dari web saat mode live/live_micro; ubah lewat shell.",
  positions_open: "Masih ada posisi terbuka di mode berjalan: tutup dulu (panic), stop native tetap di venue.",
};

/** HTTP error codes (not refusals). */
export const ERRORS_U45: Record<string, string> = {
  venue_key_live_cli_only: "Kunci API venue tidak bisa diubah dari web saat mode live/live_micro; ubah lewat shell.",
  bad_secret_format: "Format kunci tidak sesuai aturan; nilai tidak dikirim balik atau dicatat.",
  stale_base: "config.yaml berubah sejak dimuat; muat ulang.",
  aborted: "Dibatalkan.",
};

export const CANNOT_ACT_U45: Record<string, string> = {};
