# Spesifikasi F2 — Trading paper

Spesifikasi mandiri untuk sesi coding F2. Cukup baca file ini dan `CLAUDE.md`. Rujukan PRD hanya
jika ada yang kurang jelas: bagian 6.4–6.8, 6.10, 6.16, 8 (Risk Engine), 9, 11.1–11.4, dan skenario
S1–S3, S6–S8.

## Tujuan

Trading end-to-end di **paper** dengan data pasar live: market data dan cache, paper venue,
Risk Engine R1–R19, OMS dengan stop proteksi dan stop guardian, kill switch dan panic, toolset
trading untuk agent, strategi komposabel, backtest, dan metrik evaluasi. Setelah F2 lulus, paper
trading terus berjalan selama F3–F5 dibangun (B2).

**Di luar cakupan:** order ke exchange sungguhan (F3), shadow/live_micro (F3), daemon + scheduler +
Telegram (F4), memori/kurator/sub-agent (F5), perps dan DEX (F6–F7).

**Kriteria penerimaan fase (PRD bagian 13):**
- strategi contoh berjalan end-to-end di paper;
- invarian 8.4 (1–8) lulus property test;
- coverage `risk/` dan `oms/` ≥ 95%;
- `taos kill` berlaku ≤ 5 detik dan stop tetap aktif;
- `taos panic` berhasil saat feed harga disimulasikan macet;
- S8 lulus di paper venue tanpa stop native.

## Keputusan arsitektur F2 (disetujui operator, 2026-11-04)

1. **Sinkron + thread.** Venue, OMS, dan Risk Engine sinkron. Lock per profil berupa
   `threading.Lock` (padanan "async lock" FR-RISK-01). Stop guardian, poller kill switch, dan
   penjadwal strategi berjalan di thread sendiri di dalam proses `taos run`.
2. **Data pasar dari REST publik Binance** lewat `httpx` (tanpa kunci, tanpa CCXT). CCXT (MIT)
   masuk di F3 untuk order live.
3. **Cache OHLCV dan snapshot pasar di DuckDB** (`market.duckdb` per profil, kolom
   `DECIMAL(38,18)`). Ekspor/impor Parquet lewat DuckDB. Satu proses penulis (P18); `taos
   backtest` membuka read-only.
4. **Pustaka sinyal bawaan.** Strategi merujuk sinyal, stop, dan sizing bawaan lewat nama +
   parameter. Tidak ada eksekusi file Python dari folder skill.

## Struktur yang dibuat

```
src/taos/
├── domain/      # types.py (OrderIntent, MarketRules, Balance, Position, Fill, ...), rounding.py
├── marketdata/  # source.py, binance_public.py, cache.py (DuckDB), feed.py, indicators.py
├── venues/      # base.py (Venue protocol, capabilities), paper.py
├── risk/        # engine.py, checks.py, snapshot.py, killswitch.py, breakers.py
├── oms/         # oms.py, state_machine.py, ids.py, stops.py, guardian.py, reconcile.py
├── journal/     # repos.py (penulis trades.db), migrations/trades/0002_*.sql
├── tools/builtin/  # market.py, account.py, trade.py, journal.py
├── skills/      # loader.py (SKILL.md), library/ (sinyal, stop, sizing bawaan), runner.py
├── eval/        # metrics.py, backtest.py
└── runtime.py   # perakitan `taos run`
skills/ema-trend-4h/SKILL.md   # strategi contoh (operator)
```

Aturan arsitektur (ditambahkan ke `tests/architecture/`):
- `risk/` tidak mengimpor `llm/`, `core/`, `tools/`, atau `skills/`.
- `risk/` dan `oms/` bebas `float` (`test_no_float_in_finance` diperluas).
- `origin` `operator`/`guardian` hanya dibuat di `oms/guardian.py`, `oms/panic.py`, dan `cli.py`.
  Tool agent selalu menghasilkan `agent` (FR-SEC-07, test arsitektur + unit).
- Satu-satunya pemanggil `Venue.place` adalah `oms/` (test arsitektur: tidak ada impor
  `venues` dari `tools/`, `core/`, atau `skills/`).

## Dependensi baru

| Paket | Lisensi | Alasan |
|---|---|---|
| `duckdb>=2.0,<3` | MIT | Cache OHLCV dan snapshot pasar, query backtest |
| `hypothesis>=6.100,<7` (dev) | MPL-2.0 | Property-based test invarian 8.4 (NFR-05). MPL bukan keluarga GPL |

## F2-1 Tipe domain dan aturan pasar

- `domain/types.py`, semua frozen dan berbasis `Decimal`:
  - `OrderIntent` (PRD 11.1, plus `intent_id`, `created_at`);
  - `MarketRules` (`tick_size`, `lot_size`, `min_qty`, `min_notional`, `base`, `quote`);
  - `Balance` (`free`, `locked`);
  - `Position` (`qty`, `avg_entry`, `stop_price`, `stop_mode`, `realized_pnl`);
  - `Fill`, `VenueOrder`, `VenueAck`, `PriceQuote` (`bid`, `ask`, `last`, `source_ts`, `received_ts`),
    `OrderBook` (level `(price, qty)`, `source_ts`), `Candle`.
- `domain/rounding.py`:
  - `floor_to_step(value, step)` dan `round_price(price, tick, side)`: beli dibulatkan ke bawah,
    jual ke atas untuk limit; stop selalu ke arah yang lebih aman.
  - `validate_order(intent, rules)` mengembalikan daftar masalah (dipakai R6).
- **Selesai jika:** unit test pembulatan (termasuk tick `0.00000001`), validasi, dan penolakan
  `float`. Property test: hasil pembulatan selalu kelipatan step dan tidak pernah melebihi input.

## F2-2 Market data dan cache DuckDB

- `MarketDataSource` (protocol): `quote(symbol)`, `order_book(symbol, depth)`,
  `candles(symbol, timeframe, since, limit)`, `market_rules(symbol)`.
- `BinancePublicSource` (httpx, REST publik spot): ticker buku, depth, klines, exchangeInfo.
  - Semua angka dari string JSON → `Decimal` (tidak pernah lewat float).
  - Timestamp sumber dibawa di setiap data.
  - Retry/backoff seperti F1; error → `MarketDataError` transient.
  - Base URL bisa diganti (testnet/mirror).
- `MarketCache` (DuckDB, `market.duckdb`):
  - tabel `candles (venue, symbol, timeframe, open_time, o, h, l, c, v)` ber-PK;
  - upsert idempoten; `missing_ranges` agar data historis tidak diminta ulang (FR-MD-02);
  - `export_parquet` / `import_parquet`.
- `PriceFeed` (thread): polling quote per simbol aktif (default 2 detik), menyimpan `PriceQuote`
  terakhir dengan `received_ts`. `is_stale(max_age)` dipakai R4. Peringatan log jika stale >
  `stale_alert_after_s` (default 120).
  - Stop guardian memakai **instans `PriceFeed` terpisah** (FR-MD-05).
  - Feed bisa dipaksa macet di test (`FrozenFeed`).
- `indicators.py` (Decimal, deterministik): SMA, EMA, RSI, ATR, Bollinger, VWAP. Hasil berupa nilai
  terakhir + beberapa titik ringkas, bukan array panjang (FR-MD-04).
- Config profil baru: `marketdata: {source: binance_public, base_url?, poll_interval_s: 2,
  stale_alert_after_s: 120}`.
- **Selesai jika:** test offline dengan `MockTransport` (parsing Decimal, timestamp, error), cache
  idempoten + rentang hilang + Parquet bolak-balik, stale detection, dan indikator dicocokkan dengan
  nilai referensi yang dihitung manual.

## F2-3 Paper venue

- `Venue` (protocol, sinkron): `name`, `balances()`, `positions()`, `open_orders()`,
  `market_rules(symbol)`, `place(order) -> VenueAck`, `cancel(client_order_id) -> VenueAck`,
  `fetch_fills(since)`, `capabilities()`.
- `VenueCapabilities`: `native_stop`, `attached_stop`, `oco`, `reduce_only_native`,
  `cancel_on_disconnect`.
- `PaperVenue` (FR-VEN-02):
  - Fill memakai order book live dari `MarketDataSource`. Market order menyapu level book
    (slippage berbasis kedalaman). Limit terisi saat harga melewati.
  - Partial fill bila kedalaman kurang.
  - `stop_market`/`stop_limit` dieksekusi saat harga menyentuh trigger, **hanya jika
    `native_stop` aktif** di config.
  - Fee: `fee_bps` (default 10). Untuk spot buy, fee dipotong dari **base asset** (meniru Binance).
  - Saldo virtual awal dari `equity_allocation` dalam quote; disimpan di trades.db (tabel
    `paper_balances`, migrasi 0002).
  - Kemampuan bisa diatur per venue di config (`paper: {native_stop: false, ...}`) untuk meniru
    venue target.
  - Injeksi kegagalan untuk test: `fail_next(operation, times)`.
- **Selesai jika:** test fill market/limit/partial, fee base asset, stop native vs tanpa native,
  saldo tidak pernah negatif, injeksi kegagalan, dan state bertahan setelah restart.

## F2-4 Risk Engine R1–R19

- `RiskSnapshot` (frozen), dibangun oleh OMS dari cache (bukan dari LLM):
  - saldo, posisi, order aktif + in-flight, quote terkini + umur, order book;
  - PnL hari ini (hari mulai 00:00 WIB), ekuitas awal hari, ekuitas puncak;
  - kemampuan venue, aturan pasar, status rekonsiliasi;
  - laju order (menit, hari), biaya LLM hari ini, status kill switch.
- `RiskEngine.evaluate(intent, snapshot) -> RiskDecision` menjalankan R1–R19 berurutan, persis
  tabel PRD 8.2 termasuk kolom "pengurang risiko saat kill switch" dan FR-RISK-07:
  - Pemeriksaan murni (tanpa I/O), mengembalikan `CheckResult(name, passed, category, value,
    limit, detail)`.
  - Exception di pemeriksaan mana pun → `REJECTED` (fail-closed). Keputusan deterministik.
  - **Committed exposure** sesuai 8.1: order `reduce_only` tidak mengurangi exposure sebelum terisi.
  - R8: plafon `live_micro` sudah diimplementasi walau mode itu baru dipakai di F3. Venue tanpa
    `native_stop` → ≤ 1% ekuitas.
  - R11/R12 (perps) mengembalikan "tidak berlaku" untuk spot.
  - R17: biaya LLM hari ini (yang sudah dihargai) ≤ budget mode (NFR-11). Biaya tanpa harga tidak
    memblokir di `paper`, tapi memblokir di mode lain.
  - `risk_overrides` strategi hanya boleh **memperketat** (divalidasi saat skill dimuat).
- Pengurang risiko: cancel, `reduce_only`, atau menutup posisi. Dari `operator`/`guardian`: hanya
  pemeriksaan kewarasan (qty ≤ posisi, sisi benar, simbol/venue valid).
- `KillSwitch`: status dari tabel `kill_switch_events` (global/venue, kill/panic). Diaktifkan
  otomatis oleh R15/R16 dan pemutus sirkuit 8.3 (5 error venue beruntun; ≥ 10 penolakan policy
  dalam 10 menit; stop gagal + penutupan darurat gagal). Hanya `taos resume` yang mematikannya.
- Cooldown 60 detik setelah penolakan transient.
- Setiap keputusan dicatat ke `risk_decisions` dengan `details_json` (nilai vs batas per
  pemeriksaan) dan `config_hash` (FR-RISK-05).
- **Selesai jika:** unit test per pemeriksaan (lulus/gagal/tepi) dan **property test Hypothesis
  untuk invarian 8.4 nomor 1–7**. Coverage `risk/` ≥ 95%.

## F2-5 OMS, stop proteksi, dan stop guardian

- `Oms.submit(intent)`: di bawah lock profil, bangun snapshot → `RiskEngine.evaluate` → catat
  keputusan → bila disetujui, simpan order `APPROVED` → `SUBMITTING` (dicatat **sebelum** dikirim,
  FR-OMS-02) → `Venue.place` → `SUBMITTED`/`VENUE_REJECTED`.
  - Satu-satunya jalur ke venue.
  - State machine FR-OMS-01; setiap transisi dicatat di `order_events`, transisi ilegal ditolak.
- `client_order_id` deterministik: `taos-<hash pendek profil>-<intent_id 12>-<peran><n>`
  (≤ 36 karakter).
- Fill (polling `fetch_fills`) → `fills` (unik per venue) → `positions`. Nilai yang diperbarui:
  `avg_entry`, `realized_pnl`, dan `net_qty` spot (fee base asset, FR-OMS-04). Dust dicatat
  terpisah.
- **Stop proteksi setelah fill** (FR-OMS-05):
  - Untuk qty yang terisi, pasang stop native (jika ada), retry 3×. Jika gagal, daftarkan ke
    guardian **dan** tutup posisi dengan market order, lalu catat kejadiannya.
  - Batas waktu: `stop_attach_timeout_s`.
- **Stop guardian** (FR-OMS-06, thread):
  - Memakai feed harga sendiri.
  - Saat harga melewati stop, kirim order pengurang risiko `origin=guardian` lewat `Oms.submit`.
  - Setiap ≤ 5 detik memastikan setiap posisi punya stop aktif. Posisi tanpa stop lebih dari
    `stop_attach_timeout_s` langsung ditutup.
  - Semua kejadian dicatat di `guardian_events`.
- `reduce_only` spot ditegakkan OMS (FR-OMS-07).
- `move_stop` hanya mengetatkan stop.
- Rekonsiliasi paper (FR-OMS-03): saat startup dan tiap 60 detik, bandingkan state lokal dengan
  `PaperVenue`. Selisih non-dust memblokir venue (R5). Dicatat di `reconciliations`.
- Restart (S6): order `SUBMITTING` dicek ke venue lewat `client_order_id`, tanpa kirim ulang buta.
  Posisi tanpa stop langsung diberi stop.
- **Selesai jika:**
  - property/simulasi untuk **invarian 8.4 nomor 8** (tidak ada posisi tanpa stop >
    `stop_attach_timeout_s` di bawah injeksi kegagalan);
  - **S8** di paper venue tanpa stop native;
  - S6 (crash saat `SUBMITTING`);
  - coverage `oms/` ≥ 95%.

## F2-6 Kill switch, panic, dan resume

- `taos kill [--venue V]`, `taos panic [--venue V] --yes`, `taos resume [--venue V] --yes`, dan
  `taos status`. CLI menulis ke `kill_switch_events` (trades.db).
- Proses `taos run` mem-poll status ≤ 1 detik:
  - **kill**: order baru ditolak, order penambah posisi dibatalkan, stop dipertahankan.
  - **panic**: semua order dibatalkan, semua posisi ditutup market dengan `origin=operator`,
    melewati R4/R7/R13. Panic tetap jalan walau feed macet (memakai harga terakhir hanya untuk
    log, bukan sebagai syarat).
- Jika `taos run` tidak berjalan, `taos panic` mengeksekusi langsung ke venue paper lewat OMS di
  proses CLI (mode darurat).
- **Selesai jika:** test end-to-end kill ≤ 5 detik dengan stop tetap aktif, dan panic dengan
  `FrozenFeed`.

## F2-7 Toolset agent: market, account, trade, journal

- `market` (read-only, `untrusted_output=false` karena dari bursa): `get_price`, `get_order_book`
  (ringkas), `get_candles` (ringkas), `get_indicator`.
- `account` (read-only): `get_balances`, `get_positions`, `get_open_orders`.
- `trade`:
  - `propose_order` membuat `OrderIntent` dengan `origin=agent` yang dipaksa kode, lalu
    `Oms.submit`. Hasilnya keputusan + alasan per pemeriksaan.
  - `cancel_order`.
  - `close_position`: qty = `floor_to_lot(min(posisi_tercatat, saldo_bebas_venue))`.
  - `move_stop`: hanya mengetatkan.
- `journal`: `search_trades` (FTS), `get_trade` (sinyal → intent → keputusan → order → fill).
- Checker gerbang berhenti F1: "order diusulkan tapi hasilnya belum dibaca" (FR-CORE-05).
- Tool tidak pernah menerima `origin`, batas risiko, atau config dari model (test).
- **Selesai jika:** test setiap tool lewat `Dispatcher`, prompt injection S7 (intent dari teks
  berita ke simbol di luar allowlist ditolak dan tercatat sebagai policy), dan E2E agent berskrip
  yang membuka posisi paper.

## F2-8 Strategi komposabel dan `taos run`

- `skills/loader.py` memuat `skills/<nama>/SKILL.md` (frontmatter PRD 11.4, divalidasi Pydantic).
  `signals`/`stop`/`sizing` merujuk pustaka bawaan:
  - sinyal: `ema_cross {fast, slow}`, `rsi_reversion {period, low, high}`, `breakout {lookback}`;
  - stop: `atr_stop {period, mult}`, `pct_stop {pct}`;
  - sizing: `risk_per_trade {pct}` (berbasis R19), `fixed_pct {pct}`.
- `decision_mode` (FR-SKL-05):
  - `script`: kode memutuskan;
  - `llm_filter`: sinyal kandidat dikirim ke agent dengan tool `review_candidate` (setuju / tolak /
    perkecil 0–1 / ketatkan stop);
  - `llm_full`: agent memutuskan sendiri lewat `propose_order`, tetap dibatasi R8/R18/R19.
- Indeks ringkas strategi aktif masuk slot "Active strategies" di prompt saat sesi dibuat (F1-5).
- `taos run --profile <p>` (foreground, padanan daemon F4): rakit market data, paper venue, OMS,
  guardian, poller kill switch, dan penjadwal strategi (cron sederhana dari `schedule`). Setiap
  sinyal dicatat di `signals` (idempotency key per candle) sebelum diproses.
- Strategi contoh: `skills/ema-trend-4h/SKILL.md` (BTC/USDT, `ema_cross` 20/50, `atr_stop` 2×,
  `risk_per_trade` 0.5%, mode `script`).
- **Selesai jika:** E2E dengan data pasar berskrip: strategi contoh menghasilkan sinyal → intent →
  keputusan risk → order → fill → stop proteksi → stop tersentuh → posisi tertutup. Semua tertaut
  di journal (FR-JRN-02).

## F2-9 Backtest

- `taos backtest <skill> --from --to [--timeframe]`:
  - mengisi cache DuckDB yang kurang lalu memutar candle;
  - hanya bagian `script` (FR-SKL-06);
  - fill disimulasikan dari OHLC dengan fee dan slippage konstan yang bisa diatur, stop dieksekusi
    intrabar secara konservatif (stop dulu jika high dan low sama-sama tersentuh);
  - Risk Engine yang sama dipakai dengan snapshot simulasi.
- Output: metrik F2-10 + daftar trade, bisa `--json`.
- **Selesai jika:** backtest deterministik (dua run identik), tanpa lookahead (sinyal hanya dari
  candle yang sudah tutup, ada test-nya), dan cocok dengan kasus kecil yang dihitung manual.

## F2-10 Metrik evaluasi

- `eval/metrics.py` (FR-EVAL-02), dari journal atau hasil backtest: return bersih setelah fee dan
  biaya LLM, max drawdown, Sharpe (tahunan, dari return harian), expectancy, win rate, jumlah trade,
  biaya LLM total dan per trade.
- Baseline (FR-EVAL-01): buy & hold aset dan periode yang sama; versi `script` dari strategi yang
  sama (dijalankan berdampingan di paper bila `decision_mode` ≠ `script`).
- Alokasi biaya LLM ke strategi dan sinyal (FR-EVAL-03): `llm_costs` di trades.db diisi saat
  `model_usage` dicatat untuk sesi yang terkait strategi/sinyal.
- `taos report --profile <p> [--strategy s] [--since]`.
- **Selesai jika:** metrik dicocokkan dengan kasus kecil yang dihitung manual (termasuk drawdown dan
  expectancy), dan biaya LLM teralokasi.

## F2-11 Toolset research (issue #24)

Mengikuti `docs/06-spesifikasi-cleanroom-research.md` dan B17. Dikerjakan setelah F2-7.

## Kriteria penerimaan F2

Status per 2026-11-08 (semua issue milestone F2 ditutup):

- [x] CI hijau: ruff, pyright strict, pytest, test arsitektur (lapisan, no-float risk/oms, origin,
      satu jalur ke venue, lisensi). Test arsitektur `origin` baru ada di
      `tests/architecture/test_origin_provenance.py` (2026-11-11, FR-SEC-07).
- [x] Coverage `src/taos` ≥ 80% (96%); `risk/` (98%) dan `oms/` (95%) ≥ 95%.
- [x] Invarian 8.4 nomor 1–8 lulus property/simulation test (`tests/unit/risk/test_invariants.py`,
      `tests/integration/oms/test_scenarios.py`).
- [x] Strategi contoh berjalan end-to-end di paper: E2E berskrip (`tests/integration/test_run.py`),
      uji manual `taos run` dengan data live Binance, dan backtest data nyata.
- [x] `taos kill` ≤ 5 detik dan stop tetap aktif; `taos panic` berhasil dengan feed macet; S8 lulus
      tanpa stop native (`tests/integration/oms/test_panic.py`, `test_scenarios.py`).
- [x] Tidak ada test yang memanggil jaringan sungguhan atau menulis ke `~/.taos`.

Catatan terbuka untuk fase berikutnya:
- #50: dust spot menumpuk dan tidak ikut dijual (perlu review silang B15).
- Thread tool yang timeout bisa hidup melewati `runtime.close`; posisi milik strategi yang
  diarsipkan dievaluasi dengan batas profil.
- Baseline "versi script" di `taos report` memakai backtest periode yang sama, bukan shadow run
  berdampingan. `taos profile promote --script-profile <p>` (FR-EVAL-04) memakai run berdampingan
  yang tercatat bila ada, dan menulis "no script baseline recorded" bila tidak.

## Keputusan tambahan yang diambil saat menulis spesifikasi ini

Boleh dikoreksi operator sebelum issue terkait dikerjakan.

1. Hari trading untuk R15 dimulai 00:00 WIB (UTC+7), sesuai PRD.
2. R17: biaya LLM tanpa harga tidak memblokir di `paper`, tetapi memblokir di mode lain
   (fail-closed saat uang sungguhan).
3. Fee paper default 10 bps, fee spot buy dipotong dari base asset.
4. `taos run` di F2 adalah proses foreground. Daemon + RPC + Telegram tetap di F4.
5. Review silang oleh agent lain untuk PR `risk/` dan `oms/` (B15).
