# Log Keputusan Brainstorming (F0)

F0 hanya untuk brainstorming dan pengambilan keputusan; belum ada kode. Setiap keputusan yang sudah
dicatat di sini tidak dibahas ulang kecuali ada informasi baru. Setelah F0 selesai, PRD diperbarui
dari log ini.

| # | Tanggal | Topik | Keputusan | Implikasi |
|---|---|---|---|---|
| B1 | 2026-11-02 | Peran LLM | **Hybrid per strategi.** Tiap strategi memilih `decision_mode` | Frontmatter strategi mendapat field `decision_mode: script \| llm_filter \| llm_full`. Strategi `script` berjalan tanpa LLM (biaya nol, deterministik, bisa di-backtest penuh). Strategi yang sama bisa dijalankan di dua mode sebagai uji A/B bawaan (lihat B4) |
| B2 | 2026-11-02 | Cakupan MVP | **Ikuti F0–F5 penuh** sebelum evaluasi besar | Memori, skill, sub-agent, dan kompresi dibangun sebelum live. Mitigasi: paper trading dimulai sejak F2 selesai dan terus berjalan selama F3–F5 dibangun, sehingga data evaluasi terkumpul paralel |
| B3 | 2026-11-02 | Reuse vs bangun | **CCXT (MIT) untuk koneksi exchange; Risk Engine, OMS, backtest, dan agent core ditulis sendiri** | Tidak ada dependensi GPL/LGPL di inti. Seluruh kode TAOS milik operator |
| B4 | 2026-11-02 | Evaluasi | **A/B terhadap baseline.** Setiap strategi dibandingkan dengan buy & hold dan versi `script`-nya sendiri | Metrik wajib sejak F2: return bersih setelah fee **dan** biaya LLM, max drawdown, Sharpe, expectancy, jumlah trade. Journal mencatat biaya LLM per keputusan agar bisa dialokasikan ke strategi |
| B5 | 2026-11-02 | Venue pertama | **CEX global: Binance / Bybit / OKX** (salah satu dipilih dulu) | Stop native dan testnet tersedia. Operator memastikan akses dan legalitas dari Indonesia. Venue spesifik: lihat B8 |
| B6 | 2026-11-02 | Strategi | **Strategi harus bisa dibangun custom**: trend, mean-reversion, news/event, atau kombinasinya (hybrid) | Framework strategi harus komposabel (lihat usulan B9), bukan satu strategi hardcoded |
| B7 | 2026-11-02 | Budget LLM | **≤ USD 20/hari per profil** | Biaya LLM wajib dihitung ke PnL strategi (B4). Lihat catatan ekonomi di B10 |
| B8 | 2026-11-03 | Venue spesifik | **Binance** sebagai venue pertama (spot, testnet untuk F3) | Operator memastikan akses akun dari Indonesia |
| B9 | 2026-11-03 | Model strategi | **Komposabel**: universe + sumber sinyal (`script` / `event` / `regime`) + `decision_mode` (`script` / `llm_filter` / `llm_full`) + stop/exit + sizing. **Di mode `llm_full`, LLM boleh menentukan stop dan ukuran sendiri** | Batas tetap ditegakkan kode: R8 (ukuran), R18 (stop wajib, sisi benar), R19 (rugi per trade ≤ 1%). Usulan pengaman tambahan: jarak stop minimum (mis. ≥ 0.5×ATR) agar stop tidak di dalam noise; stop tidak boleh dilonggarkan setelah entry (`move_stop` hanya mengetatkan). Komponen LLM dinilai lewat forward test (paper/shadow), bukan backtest, karena lookahead bias data latihan |
| B10 | 2026-11-03 | Biaya LLM vs modal | **Modal live dinaikkan agar biaya LLM proporsional.** Modal live penuh belum ditentukan; **rasio biaya LLM maksimum 10% modal per bulan** | Budget LLM profil live = `modal × 10% ÷ 30` per hari, dihitung otomatis saat promosi ke live (mis. modal USD 6.000 → USD 20/hari). Paper, shadow, dan live_micro memakai budget riset ≤ USD 20/hari (B7). Strategi tetap harus mengalahkan versi `script`-nya setelah biaya (B4) |

## Topik terbuka (didiskusikan terpisah)

| # | Topik | Usulan saat ini | Dibutuhkan sebelum |
|---|---|---|---|
| T1 | Modal live_micro per venue (Q2) | USD 250–300 (2% per order = USD 5–6, pas dengan minimum order Binance) | F3 |
| T2 | Batas risiko default (Q9) | 2%/order, 10%/aset, 30% total, rugi harian −3%, drawdown −10%, rugi per trade 1%, leverage maks 3x | F2 |
| T3 | Modal live penuh | Belum ditentukan; budget LLM live dihitung otomatis dengan rasio 10% (B10) | Promosi ke live |
| T4 | Sisa Q1, Q3–Q8 di PRD bagian 16 | Usulan di PRD v0.2 | Fase terkait |
| T5 | Cara kerja hemat token saat membangun (CLAUDE.md repo, satu sesi per fase kecil) | Belum dibahas | Awal F1 |
| T6 | Sinkronisasi PRD dengan B1–B10 (field `decision_mode`, A/B wajib, budget per mode, pengaman stop `llm_full`) | PRD v0.3 setelah F0 selesai | Akhir F0 |
