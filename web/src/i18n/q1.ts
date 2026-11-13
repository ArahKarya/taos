/**
 * UI text of Q1 edge vs random entries (Indonesian). Server notes and the promotion warning are
 * English; known ones are translated by pattern, anything else is shown as sent.
 */
import { fmt } from "./index";

export const q1 = {
  pane: "Edge vs acak",
  livePane: "Edge vs acak (journal)",
  label: {
    strong: "KUAT",
    suggestive: "INDIKATIF",
    random_like: "MIRIP ACAK",
    insufficient: "DATA KURANG",
  } as Record<string, string>,
  word: {
    strong: "kuat",
    suggestive: "indikatif",
    random_like: "mirip acak",
    insufficient: "data kurang",
  } as Record<string, string>,
  explain: {
    strong: "Kecil sekali kemungkinan hasil ini didapat dengan masuk pasar secara acak (p disesuaikan < 0.01); ini bukti edge, bukan jaminan.",
    suggestive: "Hasil ini lebih baik dari kebanyakan entry acak (p disesuaikan < 0.05), tetapi buktinya belum kuat; tambah data dulu.",
    random_like: "Hasil ini bisa didapat dengan masuk pasar secara acak; belum ada bukti edge.",
    insufficient: "Episode independen kurang dari 20; hasil ini belum menjadi bukti ke arah mana pun.",
  } as Record<string, string>,
  explainUnknown: "Status uji tidak dikenal ({status}).",
  keys: {
    observed: "hasil strategi",
    median: "acak: median",
    p95: "acak: p95",
    p: "p",
    pAdj: "p disesuaikan",
    trials: "konfigurasi dicoba",
    sample: "episode / trade",
    excluded: "dikecualikan",
  },
  sample: "{episodes} episode / {trades} trade",
  notEnough: "data kurang",
  aboveMedian: "di atas median acak",
  belowMedian: "di bawah median acak",
  seed: "seed {seed} · {runs} simulasi entry acak",
  trial: "percobaan: {kind} · {configs} konfigurasi",
  method: "Simulasi: simbol, arah, lama tahan dan biaya sama, hanya waktu masuk yang acak. Total return per trade, ukuran posisi tidak dihitung.",
  show: "Edge vs acak",
  loading: "memuat hasil uji",
  none: "Tidak ada uji edge untuk job ini (job lama, atau sweep yang memang tidak diuji).",
  noTrades: "Belum ada trade tertutup untuk diuji.",
  all: "semua trade",
  recent: "30 trade terakhir",
  computed: "dihitung {at} · {trials} konfigurasi dicoba",
  stateNa: "Uji edge belum tersedia untuk profil ini.",
  advisoryTitle: "PERTIMBANGKAN JEDA",
  advisory:
    "30 trade terakhir strategi ini ({episodes} episode) mirip entry acak (p disesuaikan {p}). Ini saran, bukan aksi: tidak ada yang dijeda otomatis. Kalau setuju, pakai tombol \"{pause}\" di panel Kontrol strategi.",
  advisoryInactive: "30 trade terakhir strategi ini ({episodes} episode) mirip entry acak (p disesuaikan {p}). Strategi sudah tidak aktif ({status}); tidak ada yang perlu dijeda.",
  toControl: "ke Kontrol strategi",
  promoCol: "edge",
};

export function sigLabel(status: string): string {
  return q1.label[status] ?? status.toUpperCase();
}

export function sigExplain(status: string): string {
  return q1.explain[status] ?? fmt(q1.explainUnknown, { status });
}

const NOTES: [RegExp, (m: RegExpExecArray) => string][] = [
  [/^fewer than (\d+) independent episodes; the result is not evidence either way$/, (m) => `kurang dari ${m[1]} episode independen; hasil ini belum menjadi bukti ke arah mana pun`],
  [/^many trades repeat the same market move; the effective sample is the episode count$/, () => "banyak trade mengulang gerak pasar yang sama; sampel efektif adalah jumlah episode"],
  [/^p adjusted for (\d+) configurations tried for this strategy$/, (m) => `p disesuaikan untuk ${m[1]} konfigurasi yang dicoba pada strategi ini`],
  [/^(\d+) trades excluded \(not enough candles\)$/, (m) => `${m[1]} trade dikecualikan (candle tidak cukup)`],
];

export function noteText(note: string): string {
  for (const [re, out] of NOTES) {
    const m = re.exec(note);
    if (m) return out(m);
  }
  return note;
}

const RANDOM_WARNING = /^(?:([\w.-]+): )?results so far are indistinguishable from random entries \(p_adj=([^)]*)\); consider more paper time before promoting\.?$/;

/** §3.2 warning of the promotion evaluation; other warnings pass through unchanged. */
export function promotionWarningText(w: string): string {
  const m = RANDOM_WARNING.exec(w.trim());
  if (!m) return w;
  const prefix = m[1] ? `${m[1]}: ` : "";
  return `${prefix}Hasil sejauh ini tidak bisa dibedakan dari entry acak (p disesuaikan ${m[2]}); pertimbangkan waktu paper lebih lama sebelum promosi.`;
}
