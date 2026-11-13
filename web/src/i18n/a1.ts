/**
 * UI text of A1 autopilot (Indonesian): the panel on Strategi, the `autopilot` settings group
 * with its BERBAHAYA warning, and the `autopilot-off` action. Codes from the server (state,
 * action, verdict, result_code) are translated here with a fallback that shows the code.
 */
import { lookup } from "../lib/autopilot";
import { fmt } from "./index";

export const a1 = {
  pane: "Autopilot",
  na: "Autopilot belum tersedia di daemon/dashboard ini (versi lama).",
  state: {
    off: "OFF",
    on: "ON",
    halted: "HALTED",
  } as Record<string, string>,
  stateText: {
    off: "Mati. LLM tidak mengelola strategi. Menyalakan hanya lewat Pengaturan.",
    on: "Menyala: LLM memilih aktifkan/jeda/tune/backtest di dalam pagar kode, di semua profil yang mengaktifkannya.",
    halted: "Berhenti sendiri karena pagar terlampaui. Menyalakan lagi hanya oleh operator lewat Pengaturan.",
  } as Record<string, string>,
  stateLabel: "status",
  reason: "alasan",
  since: "sejak",
  next: "siklus berikutnya",
  nextNone: "-",
  quota: "kuota hari ini (WIB)",
  actions: "aksi pengubah",
  backtests: "backtest",
  used: "{used} / {max}",
  decisions: "Keputusan",
  decisionsCount: "{n} terakhir",
  decisionsEmpty: "Belum ada keputusan autopilot.",
  cols: { at: "waktu", action: "aksi", strategy: "strategi", verdict: "hasil", reason: "alasan LLM" },
  detail: {
    cycle: "siklus",
    params: "parameter",
    detail: "catatan validator/eksekusi",
    noParams: "(tanpa parameter)",
    id: "id",
  },
  actionNames: {
    activate: "aktifkan",
    pause: "jeda",
    tune: "tune",
    backtest: "backtest",
    hold: "tahan",
    // System rows (written by the autopilot itself, not proposed by the model).
    skip: "siklus dilewati",
    halt: "berhenti",
    off: "dimatikan",
    invalid_output: "output model ditolak",
    restart: "restart daemon",
  } as Record<string, string>,
  verdicts: {
    applied: "DITERAPKAN",
    rejected: "DITOLAK",
    skipped: "DILEWATI",
    failed: "GAGAL",
  } as Record<string, string>,
  guardNote: "Tidak pernah bisa: batas risiko, allowlist, kunci, kill switch, mode profil. Mematikan di sini langsung; menyalakan hanya lewat Pengaturan.",
  settingsLink: "ke Pengaturan autopilot",
  off: {
    button: "Matikan autopilot",
    title: "MATIKAN AUTOPILOT",
    effect: "Autopilot profil ini dimatikan SEKARANG: tidak ada siklus keputusan baru. Strategi, versi, dan job backtest yang sudah berjalan tetap seperti adanya (tidak dibatalkan). Menyalakan lagi hanya lewat Pengaturan (ditahan 30 menit di profil berjalan).",
    confirm: "Matikan autopilot",
    stateFact: "status autopilot",
    stateUnknown: "TIDAK TERBACA (mematikan tetap bisa)",
  },
  /** The settings group (`autopilot.*` paths). */
  settings: {
    section: "Autopilot",
    danger: "BERBAHAYA",
    title: "Autopilot: LLM mengelola strategi sendiri",
    lines: [
      "Bila menyala, LLM utama profil memutuskan sendiri tiap siklus: MENGAKTIFKAN, MENJEDA, MEN-TUNE parameter (versi strategi baru), dan menjalankan BACKTEST, di SEMUA profil yang mengaktifkannya, TERMASUK profil uang sungguhan (live/live_micro).",
      "Yang TIDAK PERNAH bisa disentuhnya: batas risiko, allowlist, kunci/rahasia, kill switch, dan mode profil. Order tetap lewat Risk Engine → OMS.",
      "Menyalakan adalah pelonggaran: di profil yang berjalan ditahan 30 menit dan butuh nama profil diketik. Mematikan selalu langsung.",
      "Berhenti sendiri (HALTED) bila kill switch aktif, rekonsiliasi galat, rugi hari ini ≥ batas rugi harian autopilot, atau drawdown ≥ batas drawdown autopilot. Menyalakan lagi hanya oleh operator.",
    ],
    enabling: "Anda MENYALAKAN autopilot. Baca peringatan di atas: keputusan strategi akan diambil oleh LLM, termasuk di uang sungguhan.",
    reviewTitle: "BERBAHAYA · AUTOPILOT DINYALAKAN",
    reviewBody: "LLM akan mengaktifkan/menjeda/men-tune/mem-backtest strategi sendiri di profil ini{live}. Tidak bisa mengubah batas risiko, allowlist, kunci, kill switch, atau mode. Berhenti sendiri pada kill switch, galat rekonsiliasi, rugi harian, atau drawdown di atas ambang autopilot.",
    reviewLive: " (UANG SUNGGUHAN)",
  },
  labels: {
    "autopilot.enabled": "Autopilot menyala",
    "autopilot.interval_minutes": "Jarak antar siklus",
    "autopilot.max_active": "Strategi aktif maks (dikelola)",
    "autopilot.max_actions_per_day": "Aksi pengubah per hari maks",
    "autopilot.max_backtests_per_day": "Backtest per hari maks",
    "autopilot.cooldown_hours": "Jeda per strategi antar aksi",
    "autopilot.stop_on_daily_loss_pct": "Berhenti bila rugi hari ini ≥",
    "autopilot.stop_on_drawdown_pct": "Berhenti bila drawdown ≥",
  } as Record<string, string>,
  units: {
    min: "menit",
    minutes: "menit",
    h: "jam",
    hours: "jam",
  } as Record<string, string>,
};

/**
 * `autopilot-off:<result_code>` of a successful action (merged into `u3.outcome`). The server
 * answers `turned_off` (was on or halted) or `already_off`; both are `200 done`.
 */
export const OUTCOMES_A1: Record<string, string> = {
  "autopilot-off:turned_off": "Autopilot dimatikan. Tidak ada siklus keputusan baru.",
  "autopilot-off:already_off": "Autopilot memang sudah mati; tidak ada yang berubah.",
};

/** `result_code` of a `409 refused` for `autopilot-off` (no executor on an older daemon). */
export const REFUSED_A1: Record<string, string> = {
  unavailable: "Autopilot belum tersedia di daemon ini.",
};

const word = (table: Record<string, string>, code: unknown): string | undefined => lookup(table, code);

export const stateWord = (state: string): string => word(a1.state, state) ?? String(state).toUpperCase();
export const stateText = (state: string): string => word(a1.stateText, state) ?? "";
export const actionWord = (action: string): string => word(a1.actionNames, action) ?? String(action);
export const verdictWord = (verdict: string): string => word(a1.verdicts, verdict) ?? String(verdict).toUpperCase();
export const quotaText = (used: number, max: number): string => fmt(a1.used, { used, max });
