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
| B11 | 2026-11-03 | Batas risiko default (T2/Q9) | **Disetujui**: 2%/order, 10%/aset, 30% total, rugi per trade 1%, rugi harian −3%, drawdown −10%, leverage maks 3x | Berlaku untuk semua profil; strategi boleh memperketat, agent tidak bisa melonggarkan. Contoh modal USD 1.000: rugi per trade ≤ USD 10, berhenti otomatis setelah rugi USD 30/hari atau turun USD 100 dari puncak |
| B12 | 2026-11-03 | Konfigurasi angka | **Semua angka (modal, batas risiko, budget LLM, timeout) adalah default yang bisa dikonfigurasi operator** per profil di `config.yaml`; strategi hanya boleh memperketat | Agent tidak punya akses. Perubahan butuh restart; hash config dicatat di journal. Validasi startup/`taos doctor` menolak kombinasi tidak masuk akal (mis. modal di bawah minimum order, rugi harian < rugi per trade) |
| B13 | 2026-11-03 | Modal live_micro (T1/Q2) | **Default USD 300** per venue (2% per order = USD 6, di atas minimum order Binance) | Bisa diubah (B12). Jika modal lebih kecil, lantai notional R8 aktif otomatis. Rugi maksimum tahap ini ±USD 30 sebelum berhenti total (B11) |
| B14 | 2026-11-03 | Sisa Q1, Q3–Q8 (T4) | **Default disetujui**: USDT untuk Binance (IDR untuk profil lokal); Claude Sonnet utama + Claude Haiku aux; gaya trading per strategi (default scan 15 menit, 1h–4h); dev/paper di Mac/Pi, live di VPS Singapura/Tokyo (diputuskan F3); RSS terkurasi + kalender makro, web search bebas mati; `/kill` mempertahankan stop, `/panic` menutup semua; backtest untuk bagian `script` saja | Semua bisa dikonfigurasi (B12) |
| B15 | 2026-11-03 | Cara kerja hemat token (T5) | **Disetujui**: spesifikasi per fase di `docs/specs/` (ditulis tepat sebelum fase dimulai); `CLAUDE.md` pendek di root; satu sesi = satu GitHub Issue (milestone per fase), test dulu; model terkuat untuk risk/OMS/stop guardian, model hemat untuk boilerplate; review silang agent lain hanya untuk risk/OMS; sesi coding dimulai baru dan hanya membaca `docs/` (menjaga clean-room) | PRD tidak dibaca utuh di sesi coding |
| B16 | 2026-11-03 | Penomoran fase | **F0 dipecah**: F0-A Perancangan (brainstorming, selesai) dan F0-B Fondasi (kode pertama) | Nomor F1–F8 tidak berubah |
| B17 | 2026-11-03 | Riset pasar | **Toolset `research` dibangun clean-room dari konsep Agent-Reach (MIT)**, bukan memasang CLI-nya. Hanya saluran tanpa login: pencarian + baca web, GitHub, metadata + subtitle YouTube | Spesifikasi `06-spesifikasi-cleanroom-research.md` (R1–R21). Tanpa penyalinan cookie browser. yt-dlp tanpa ekstra default (mutagen GPL); klien Bilibili dilewati (GPL/LGPL). Semua hasil ditandai untrusted (NFR-10). Dikerjakan di F2 |
| B18 | 2026-11-04 | Arsitektur F2 | **Sinkron + thread** (lock profil `threading.Lock`); **data pasar REST publik Binance** via httpx (CCXT di F3); **cache OHLCV DuckDB** (`DECIMAL(38,18)`, ekspor Parquet) untuk jangka panjang; **pustaka sinyal bawaan** (nama + parameter), tanpa eksekusi `scripts/*.py` dari folder skill | Detail di `docs/specs/F2-trading-paper.md`. DuckDB satu penulis per proses (cocok dengan P18); skrip kustom ditinjau ulang di F5 |

## Topik terbuka (didiskusikan terpisah)

| # | Topik | Usulan saat ini | Dibutuhkan sebelum |
|---|---|---|---|
| T3 | Modal live penuh | Belum ditentukan; budget LLM live dihitung otomatis dengan rasio 10% (B10) | Promosi ke live |

**F0-A selesai 2026-11-03.** Semua topik terbuka sudah diputuskan, kecuali T3 (modal live penuh) yang baru dibutuhkan saat promosi ke live.
