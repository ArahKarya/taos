# Review Arsitektur & Jawaban Pertanyaan Terbuka — PRD TAOS v0.1

> Sumber: review oleh Gemini (agent reviewer), 2026-11-02. Ini ringkasan padat dari teks review
> aslinya (semua temuan, solusi, dan jawaban dipertahankan; uraian panjang dipadatkan).
> Hasil integrasinya ada di `PRD-TAOS.md` v0.2. Koreksi Claude atas draf Gemini tercatat di
> bagian 0 PRD (K-01..K-08).

| Atribut | Detail |
| :--- | :--- |
| **Dokumen yang Direview** | `PRD-TAOS.md` (Versi 0.1 — 2026-11-02) |
| **Fokus Review** | Keselamatan Dana (`taos.risk` & `taos.oms`), Desain Clean-Room (2.3), Kriteria Penerimaan (13), & Pertanyaan Terbuka (16) |
| **Status Evaluasi** | **LULUS DENGAN REVISI KRITIS TERUKUR (Siap naik ke v0.2 & masuk F0)** |
| **Tanggal Review** | 2026-11-02 |

## Ringkasan temuan

| ID | Temuan | Solusi yang diusulkan |
|---|---|---|
| KRITIS-01 | Modal `live_micro` USD 50–100 × R8 2% = USD 1–2, di bawah minimum notional bursa (USD 5–10), sehingga semua order deadlock antara R6 dan R8 | Modal USD 250–300, atau lantai `max(2% ekuitas, 1.25 × min_notional)` dengan plafon USD 15 dan R9 20% khusus `live_micro` |
| KRITIS-02 | `OrderIntent` tidak punya tipe stop; stop-loss bergantung pada LLM bangun (S2) | Tipe `stop_market/stop_limit/take_profit_market`, `trigger_price`, `attached_stop_loss`; pemeriksaan R18 wajib stop-loss dengan jarak rugi terbatas |
| KRITIS-03 | Eksposur dihitung dari posisi terisi saja; order in-flight lolos satu per satu | Worst-Case Committed Exposure (posisi + order aktif/in-flight non-reduce-only) di bawah lock atomik per profil |
| TINGGI-01 | `/kill` membatalkan semua order, termasuk stop-loss, sehingga posisi telanjang | `/kill` mempertahankan order `reduce_only`; `/panic` membatalkan semua order dan menutup semua posisi |
| TINGGI-02 | Fee spot dipotong dari base asset sehingga rekonsiliasi selisih dan `close_position` gagal (dust) | `net_qty = filled_qty − fee (jika fee_asset == base)`; `close_position` = `floor_to_lot(min(tercatat, saldo bebas))`; dust dikecualikan dari rekonsiliasi |
| TINGGI-03 | Penolakan R4 (data basi) ikut dihitung ke pemicu kill switch, sehingga kill switch salah picu | Pisahkan penghitung: pelanggaran kebijakan → kill switch; transient (R4/R7/R13) → cooldown 60 detik |
| SEDANG-01 | Model aux bisa salah menyalin posisi/PnL saat kompresi | Blok posisi/order/PnL disuntikkan secara programatis dari OMS |
| SEDANG-02 | `output_schema` sub-agent opsional sehingga laporan panjang dan boros token | Skema default `AnalystBrief` |
| RENDAH-01 | SQLite `REAL` (float) tidak presisi | Simpan angka finansial sebagai `TEXT` Decimal; larang `float` di risk/oms |

**Clean-room (2.3):** aman. Tambahan: test CI `tests/architecture/test_cleanroom_provenance.py`.

**Tambahan kriteria penerimaan:**
- F2: property test committed exposure in-flight dan `/kill` mempertahankan stop.
- F2: `taos backtest` deterministik tanpa LLM.
- F3: test potongan fee spot dan dust lulus rekonsiliasi.

## Jawaban pertanyaan terbuka (usulan reviewer)

| # | Usulan |
|---|---|
| Q1 | Satu mata uang dasar per profil: USDT (CEX global/perps/DEX), IDR (Indodax/Tokocrypto) |
| Q2 | USD 250–300 atau Rp 3–4 juta; di bawah itu aktifkan lantai notional R8 (plafon USD 15) |
| Q3 | Utama: Claude Sonnet. Aux: Claude Haiku / Gemini Flash / model mini lain, per tugas |
| Q4 | Swing 1h–4h, scan tiap 15 menit + pemicu mode monitor |
| Q5 | Pi 5/lokal untuk dev/paper (F0–F2); VPS Singapura/Tokyo untuk shadow/live (F3–F7) |
| Q6 | RSS terkurasi + kalender makro + API on-chain terstruktur; web search bebas nonaktif |
| Q7 | `/kill` batalkan order non-reduce-only, pertahankan stop; `/panic` tutup semua |
| Q8 | Ya, `taos backtest` di F2 untuk skrip deterministik |
| Q9 | Batas 8.2 dipertahankan + penyesuaian `live_micro` + R18 |
