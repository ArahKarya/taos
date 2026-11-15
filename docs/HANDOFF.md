# Handoff TAOS — konteks untuk agent berikutnya (per 14 Nov 2026, 01:30 WIB)

Baca ini dulu sebelum bekerja di repo ini dari sesi/agent lain. Instruksi coding ada di
`CLAUDE.md`; status fitur per fase di `docs/STATUS.md`; operasi Pi di `docs/runbook-pi.md`.
Operator menganggap **pengembangan sistem selesai** (14 Nov); pekerjaan berikutnya = operasi,
evaluasi strategi, dan perbaikan kecil di daftar "Masalah diketahui".

## 1. Aturan operator (wajib)

- Balas operator dalam **Bahasa Indonesia**.
- **Clean-room**: jangan membuka `/Users/yay/rea-work/upstream` atau kode proyek rujukan yang
  dikarantina (`docs/03-catatan-provenance.md`). Untuk jev-ultrafast hanya README/docs yang dibaca.
- **Rahasia**: jangan pernah menampilkan/mengulang token bot Telegram, kunci 9router/LLM, token
  dashboard, kunci wallet/exchange. Kunci exchange/wallet tidak lewat chat; operator mengisi
  `.env` profil di Pi sendiri. Email operator bersifat privat.
- **Tanpa biaya**: jangan menyarankan layanan berbayar (operator tidak punya dana).
- Jangan mengubah jaringan/WARP di Pi. Swap DEX sungguhan tetap mati. Hyperliquid mainnet ditolak
  di kode. Agent/LLM tidak boleh mengubah batas risiko, allowlist, kill switch, kunci, atau config.
- Proses: TDD (test gagal dulu), bukti sabotase, review independen (keamanan untuk jalur risiko),
  **satu** `scripts/ci.sh` penuh per branch pada commit final, Mac dulu lalu deploy ke Pi sekali,
  rehearsal Linux (`deploy/rehearsal/run.sh`) sebelum deploy.
- Trailer commit:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01Q1pekSVnQtXA8EnNdT1ftv
  ```
  Badan PR diakhiri `🤖 Generated with [Claude Code](https://claude.com/claude-code)` + tautan sesi.

## 2. Deploy dan host

- Raspberry Pi 5 (Debian 13 arm64), SSH `yay@100.101.203.54` (Tailscale saja).
- Kode `/opt/taos` (milik root, `sudo -n tar`), data `TAOS_HOME=/var/lib/taos` (milik user `taos`,
  grup `taos-ui`). Perintah CLI: `sudo -n -u taos env TAOS_HOME=/var/lib/taos
  /opt/taos/.venv/bin/taos ...` (jalankan dari `cd /tmp`).
- Layanan: `taos-run@binance-testnet`, `taos-run@hl-perps-paper`,
  `taos-dashboard@binance-testnet` (port 443, `https://taos.arahkarya.com`, hanya tailnet).
- Resep deploy (sesudah PR di-merge ke `main`, CI hijau, rehearsal lulus):
  1. Backup DB tiap profil dengan sqlite backup API ke
     `/var/lib/taos/backup-<ts>-pre-prN/<profil>/{state,trades}.db`.
  2. `git archive origin/main | ssh yay@100.101.203.54 'sudo -n tar -x -C /opt/taos'`.
  3. `sudo -n systemctl restart` ketiga layanan; cek `is-active`, traceback di journal = 0,
     `taos autopilot status`, `taos doctor`.
- Edit berkas di Pi pakai **python** (bukan `sed` di dalam `ssh '...'`: kutipan rusak). Selalu
  buat `*.bak-<alasan>-<ts>` sebelum mengubah config/SKILL.md di Pi.
- **Izin folder profil**: setiap folder di `skills/` (dan `logs/`, `pipelines/`) harus `2750`
  (setgid) bergrup `taos-ui`, berkas `0640`. Tanpa setgid, berkas yang ditulis ulang (edit tangan
  atau tune autopilot) jadi bergrup `taos` dan dashboard (`taos-dash`) gagal membaca
  ("Permission denied" di layar Strategi). Daemon tidak bisa memasang setgid
  (`RestrictSUIDSGID`), jadi perbaiki sebagai root:
  `find skills ! -path '*/.*' -exec chgrp -h taos-ui {} + ; find skills -type d -exec chmod 2750 {} +`.
  Folder strategi baru: `sudo install -d -o taos -g taos-ui -m 2750 <dir>`.
- Log profil: `/var/lib/taos/profiles/<p>/logs/{taos,errors,trades}.log`.
- **Data Hub** (`/var/lib/taos/data/market`, bersama semua profil): induknya HARUS dibuat 2750
  bergrup `taos-ui` (`deploy/provision-dashboard-user.sh` melakukannya; manual:
  `sudo install -d -o taos -g taos-ui -m 2750 /var/lib/taos/data /var/lib/taos/data/market`).
  Daemon tak bisa memasang setgid; folder/berkas di bawahnya mewarisi grup. Cek `taos doctor`
  (`shared_trees_readable` kini memeriksa `data/`). Detail: `docs/data-hub.md`.

## 3. Keadaan profil di Pi (diubah TANGAN, tidak ada di repo)

### binance-testnet — Binance Spot **Testnet**, uang mainan 300 USDT
- `mode: live_micro` (operator meminta langsung, tanpa menunggu gerbang promosi), venue `binance`
  `testnet: true`. Bukan uang sungguhan menurut `is_real_money`.
- Venue `paper: {type: paper, exchange: binance}` + allowlist `paper: [BTC/USDT]` **hanya untuk
  backtest** (mesin backtest butuh venue paper). Trading tetap lewat `binance`.
- LLM: gateway lokal openai_compat `cc/claude-sonnet-5-5` (gratis, harga 0).
- Autopilot: `enabled: true`, `dev_mode: true`, `interval_minutes: 5`, `max_active: 2`,
  `stop_on_daily_loss_pct: 1`, `stop_on_drawdown_pct: 3`. dev_mode = tanpa kuota harian, cooldown,
  dan jeda run-now (permintaan operator 13 Nov: kuota menghambat pengembangan).
- Strategi **aktif**: `rsi-reversion-1m-conservative` (RSI14<20, stop 3xATR, risiko 0,25%) dan
  `rsi-reversion-1m-aggressive` v1.0.1 (RSI7<30 → RSI>50, stop 2% pct, risiko 0,5%; salinan di
  `docs/strategies/candidates/`). `rsi-reversion-uptrend-1h` dikembalikan ke draft. Lainnya draft.
- Per 14 Nov 01:24 WIB: **belum ada trade** strategi; ekuitas 299,998 USDT (sisa dust uji koneksi
  9 Nov). Stop 1% versi pertama ditolak R18 di live; dinaikkan ke 2% pukul 01:07.
- Ekspektasi versi agresif (backtest 7 hari): ±37 trade/hari, −0,2%/hari karena biaya > pantulan
  RSI 1 menit. Jangan dipakai di luar testnet.

### hl-perps-paper — paper perps Hyperliquid
- Blok `llm` + `OPENAI_API_KEY` disalin dari binance-testnet (atas permintaan operator).
- Strategi aktif `ema-trend-perps-4h`; `breakout-48-1h-perps` draft. Autopilot **mati**.

## 4. Fitur terbaru (PR #145–#162)

- U1–U5 ruang kendali web (#145–#151), Q1 edge vs acak + registri percobaan (#152), kanal riset
  browser R2 (#153), kandidat strategi (#154, #155, #162).
- A1 autopilot (#156): siklus terjadwal → bukti angka TAOS saja → satu panggilan LLM (≤3 aksi:
  activate/pause/tune/backtest/hold) → validator deterministik → eksekutor web (actor
  `autopilot`). Spesifikasi `docs/specs/A1-autopilot.md`.
- #157 satu backtest per siklus; #158 job gagal cepat mengembalikan kuota, `backtest_unavailable`,
  `backtest_failed_recently`, `last_failed` di bukti; #159 backtest profil live dinilai mode paper
  (`simulation_config`) + `signals`/`rejected` di ringkasan; #160 run-now (CLI
  `taos autopilot run-now`, tombol dashboard); #161 `autopilot.dev_mode` (ditolak di uang
  sungguhan, juga saat autopilot mati).
- #167 tampilan terminal Ringkasan + Monitor Live (aktivitas realtime, `MON`).
- Adopsi konsep everything-claude-trading (hanya README dibaca; kode ditulis sendiri):
  - **Anti-overfitting**: Deflated Sharpe (`eval/deflated_sharpe.py`) + Monte Carlo trade
    bootstrap (`eval/monte_carlo.py`) di hasil backtest (`backtest/overfit.py`). Gerbang
    `autopilot/overfit_gate.py`: **memblokir hanya di uang sungguhan** (walk-forward ≥90 hari,
    terburuk dari 3 job terakhir, ≥30 trade, DSR ≥0,95, p95 drawdown ≤25%, bukti ≤30 hari, biaya
    ≥ venue); di testnet/paper hanya advisori di jurnal + bukti LLM (keputusan operator). Lihat
    `docs/backtest.md`.
  - **Sinyal baru** `bollinger_reversion`, `donchian_breakout` (turtle, saluran keluar terpisah),
    `macd_cross` (`skills/schema_extra.py`, `signals_extra.py`); sizing `vol_target`
    (`skills/sizing_vol.py`, tetap dipotong `max_order_pct` + Risk Engine); komponen regime
    `funding_max_pct_hour` (perps saja, tanpa data = tidak membuka; backtest tak punya riwayat
    funding → tidak membuka). Contoh draft di `skills/examples/`.
  - **Perintah baca-saja** `/trade_review [n]`, `/market_regime [tf]` (Telegram, balasan async)
    dan layar dashboard `REV`/`REG` (`review/`, RPC UI `regime` dengan cache 30 dtk +
    tenggat 6 dtk + slot/backoff sendiri).

- **Data Hub** (cabang `feat/data-hub`, belum di-merge/deploy): datasheet pasar Binance spot
  SUNGGUHAN (parquet per bulan, harga eksak) dari arsip `data.binance.vision` (sha256 diverifikasi,
  ms/µs) + REST `data-api.binance.vision`, `taos data status|backfill|export`, job daemon `data-hub`
  tiap 15 menit di proses anak berprioritas rendah (backfill awal bertahap lintas slot), layar
  dashboard `DATA` + `GET /profiles/{p}/data/coverage`, chart/RPC `candles` dilengkapi hub
  (tetap tanpa jaringan), backtest membaca hub bila menutupi rentang (catatan sumber di hasil).
  Config `datahub:` (hanya operator). Langkah deploy: jalankan provisi (lihat bagian 2), restart
  daemon, lalu `taos data backfill` atau tunggu job (~15-25 menit untuk BTC/USDT, ~130 MB).
  Spesifikasi dan cara membaca di notebook: `docs/data-hub.md`.

## 5. Masalah diketahui / langkah berikutnya

1. **Backtest timeframe 1 menit melewatkan R18 jarak stop**: hanya candle 1m dimuat, ATR 1 jam
   (dipakai R18 live, `ATR_TIMEFRAME = "1h"`) tidak ada → backtest lebih optimistis dari live.
   Perbaikan: muat juga candle 1h di data backtest (`src/taos/backtest/market.py`).
2. CLI `taos autopilot status` masih mencetak kuota "x/4" walau dev_mode (dashboard sudah benar).
3. Alasan `hold` dari LLM > 500 karakter ditolak `bad_reason` (tidak berbahaya); potong saja.
4. Gateway Telegram di Pi sering `ConnectTimeout` (errors.log); notifikasi tidak andal.
5. Belum ada strategi dengan edge (Q1: random_like/insufficient). Lihat
   `docs/strategies/candidates/README.md`.
6. Residual A1: evaluasi pertama autopilot per kunci berjalan inline di daemon.
7. Ditunda operator: akses ponsel lewat Private DNS, autopilot hl-perps-paper, dua usulan
   learning (walk-forward terjadwal); issue lama #59 (reboot Pi), #120 (testnet HL tanpa dana).
8. Strategi Pi `rsi-reversion-1m-trend` (draft, 15 Nov): varian agresif + filter regime EMA200
   1m naik dan ATR bukan 10% teratas. Backtest 8-15 Nov (BTC -15,7%): dengan fee -0,88% vs
   agresif -3,57%; tanpa fee keduanya ~impas, p seperti acak. Timeframe 1m kalah oleh fee.
   Rugi -0,465 di live 14 Nov 14:15 UTC = wick palsu testnet (low 55.966), bukan pasar nyata.
9. Data Hub belum pernah berjalan di Pi: pertama kali, awasi `journalctl -u taos-run@binance-testnet`
   dan layar MON (kind `data`) untuk kode `checksum`/`archive`/`rest_unavailable`; bila IP kena batas
   laju turunkan `TAOS_DATAHUB_PAGES_PER_S`. Pertanyaan terbuka ada di `docs/data-hub.md` ("Batas").
10. Banyak worktree agent lama di `.claude/worktrees/` (sudah di-merge lewat PR integrasi); aman
   dibersihkan setelah dicek.
