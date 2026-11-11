# Spesifikasi F0-B — Fondasi

Spesifikasi mandiri untuk sesi coding F0-B. Cukup baca file ini dan `CLAUDE.md`. Rujukan PRD hanya
jika ada yang kurang jelas.

## Tujuan

Kerangka proyek yang bisa dipercaya sebelum ada logika trading: tooling, config dan profil,
logging yang aman, database dengan migrasi, `taos init`, `taos doctor`, serta test arsitektur yang
menjaga aturan proyek sejak hari pertama.

**Di luar cakupan:** LLM, agent loop, venue, market data, Risk Engine, OMS, gateway, dan koneksi
jaringan apa pun.

## Struktur yang dibuat

```
taos/
├── pyproject.toml  uv.lock  .github/workflows/ci.yml
├── src/taos/
│   ├── __init__.py  cli.py
│   ├── config/      # schema.py, loader.py, secrets.py, validate.py, profile.py
│   ├── obs/         # logging.py (redaksi, rotasi, session context)
│   ├── journal/     # db.py, decimal_codec.py, migrations/{trades,state}/NNNN_*.sql
│   └── doctor.py
└── tests/
    ├── unit/  integration/
    └── architecture/  # test_cleanroom_provenance.py, test_dependency_licenses.py
```

Folder modul lain (`risk/`, `oms/`, dan seterusnya) **belum** dibuat.

## F0B-1 Kerangka dan CI

- Python ≥ 3.12, dikelola dengan `uv`; dependensi diberi batas atas versi mayor; `uv.lock` di-commit.
- Dependensi runtime minimal: `pydantic>=2`, `pyyaml`, `typer` (CLI), `python-dotenv`.
- Dependensi dev: `pytest`, `pytest-cov`, `ruff`, `pyright`, `pip-licenses`.
- `ruff` (lint + format) dan `pyright` mode strict untuk `src/taos`.
- Entry point CLI: `taos`.
- CI GitHub Actions (push dan PR): ruff, pyright, pytest dengan coverage, test arsitektur.
- **Selesai jika:** `uv run pytest` dan seluruh job CI hijau di repo kosong yang baru dibuat.

## F0B-2 Config dan profil

**Lokasi.** Profil disimpan di `<TAOS_HOME>/profiles/<nama>/`. `TAOS_HOME` default ke `~/.taos`,
dan bisa diganti lewat env `TAOS_HOME` (dipakai test agar tidak pernah menulis ke `~/.taos`).
Isi profil: `config.yaml`, `.env`, `trades.db`, `state.db`, `logs/`.

**Skema** (Pydantic v2, semua model `frozen`, angka finansial bertipe `Decimal`):

| Bagian | Field (default) |
|---|---|
| root | `mode` (`paper`; enum `paper/shadow/live_micro/live`), `base_currency` (`USDT`; enum `USDT/IDR`), `equity_allocation` (`300`) |
| `llm` | `provider` (`anthropic`), `model` (`claude-sonnet-5-5`), `aux` (map tugas → model; default `summarize`/`compress` = `claude-haiku-5-5`), `research_budget_usd` (`20`), `cost_ratio_monthly` (`10`, persen) |
| `venues` | map nama → `{type: paper/ccxt, exchange, market: spot/perp, min_notional?: Decimal}`; default satu venue `paper` |
| `risk` | `allowlist` (map venue → list simbol; default kosong), `max_order_pct` 2, `max_micro_order_usd` 15, `max_asset_exposure_pct` 10, `max_gross_exposure_pct` 30, `max_leverage` 3, `max_risk_per_trade_pct` 1, `daily_loss_pct` 3, `max_drawdown_pct` 10, `max_price_age_s` 10, `emergency_slippage_pct` 3, `require_stop_loss` true, `min_stop_atr_mult` 0.5, `stop_attach_timeout_s` 10 |
| `gateway.telegram` | `allowed_user_ids` (list kosong), `notify_level` (`trades`) |
| `heartbeat` | `url` (opsional) |

**Validasi kombinasi** (FR-CFG-05); setiap pelanggaran memberi pesan yang menyebut field dan
alasannya:
1. `daily_loss_pct` ≥ `max_risk_per_trade_pct`.
2. `max_asset_exposure_pct` ≤ `max_gross_exposure_pct`.
3. Semua persen > 0 dan ≤ 100; `max_leverage` ≥ 1.
4. Jika venue punya `min_notional`: `equity_allocation × max_order_pct / 100` ≥ `min_notional`,
   kecuali `mode == live_micro` (lantai R8 berlaku). Jika gagal, tampilkan modal minimum yang
   dibutuhkan.
5. `mode` selain `paper` mensyaratkan minimal satu venue non-paper.

**Rahasia** (`.env`, FR-SEC-01):
- `.env` hanya berisi rahasia. Kunci yang dikenal: `ANTHROPIC_API_KEY`, `BINANCE_API_KEY`,
  `BINANCE_API_SECRET`, `TELEGRAM_BOT_TOKEN`.
- Izin file harus `600`. Jika lebih longgar, startup dan doctor gagal.
- Rahasia hanya diakses lewat `secrets.get(name)`. Nilainya tidak pernah masuk `repr`, log, atau
  pesan exception.
- Nilai rahasia yang dimuat didaftarkan ke filter redaksi logging (F0B-3).

**Hash config.** SHA-256 dari isi `config.yaml` yang sudah dinormalisasi (dump YAML terurut dari
model hasil validasi). Hash dipakai nanti oleh Risk Engine untuk dicatat di journal.

**`taos init <profil>`:**
- Membuat folder profil.
- Menulis `config.yaml` berisi semua default beserta komentar singkat per field.
- Menulis `.env` dari template (kunci kosong, izin `600`).
- Menjalankan migrasi kedua DB.
- Menolak menimpa profil yang sudah ada kecuali dengan `--force`; dengan `--force`, buat backup
  dulu.

## F0B-3 Logging ber-redaksi

- `logging` standar. Per profil: `logs/taos.log` (INFO+), `logs/errors.log` (WARNING+), dan
  `logs/trades.log` (logger `taos.trades`). Semuanya rotating (default 10 MB × 5).
- **Filter redaksi** pada semua handler. Yang diganti menjadi `***`:
  - nilai setiap rahasia yang terdaftar;
  - pola umum: string mirip API key (≥ 32 karakter alfanumerik), hex 64 karakter (private key),
    `Bearer <token>`, dan URL dengan kredensial.
- Redaksi berlaku juga untuk teks exception dan traceback.
- `session_id` lewat `contextvars`, ditambahkan ke setiap record.
- **Selesai jika:** test memasukkan rahasia palsu ke pesan log, argumen, dan exception, lalu
  membuktikan rahasia itu tidak muncul di file log mana pun.

## F0B-4 Database dan migrasi

- `sqlite3` dengan `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`.
- Migrasi berupa file SQL bernomor per DB, dengan tabel `schema_version`. Setiap migrasi dijalankan
  dalam satu transaksi. Menjalankan ulang tidak mengubah apa pun (idempoten).
- **Decimal codec:** semua kolom harga, qty, dan nilai uang bertipe `TEXT`. Helper
  `to_db(Decimal) -> str` dan `from_db(str) -> Decimal` menolak `float` (raise `TypeError`).
- **`trades.db`** (skema awal, PRD bagian 10): `strategies`, `signals`, `order_intents`,
  `risk_decisions`, `orders`, `order_events`, `fills`, `positions`, `pnl_snapshots`,
  `kill_switch_events`, `guardian_events`, `reconciliations`, plus FTS5 `trades_fts` (rationale dari
  `signals` dan `order_intents`) yang diisi trigger. Tambahan untuk evaluasi (FR-EVAL-03): tabel
  `llm_costs` (session_id, strategy_id?, signal_id?, model, task, input_tokens, output_tokens,
  cost_usd TEXT, at).
- **`state.db`:** `sessions`, `messages`, `model_usage`, plus FTS5 atas `messages.content` yang
  diisi trigger.
- Kolom wajib: lihat PRD bagian 10. Gunakan `CHECK` untuk enum (status, mode, origin, kategori).
  Gunakan `UNIQUE` untuk `orders.client_order_id` dan `(venue, venue_fill_id)` pada `fills`.
- **Selesai jika:** test membuktikan migrasi idempoten, FTS terisi lewat trigger, constraint
  `UNIQUE`/`CHECK` menolak data salah, dan Decimal bolak-balik tanpa kehilangan presisi
  (mis. `0.00000001`, `123456789.123456789`).

## F0B-5 `taos doctor`

Tanpa jaringan di F0-B. Pemeriksaan:
1. Versi Python.
2. Config valid (termasuk validasi kombinasi).
3. Izin `.env` = `600`.
4. Rahasia yang dibutuhkan config tersedia. Hanya dicek ada atau tidaknya, nilainya tidak pernah
   dicetak.
5. Kedua DB ada dan migrasinya mutakhir.
6. Folder log bisa ditulis.

Output berupa tabel ✓/✗ dengan saran perbaikan. Exit code `0` jika semua lulus, `1` jika ada yang
gagal. Opsi `--json` untuk output mesin.

## F0B-6 Test arsitektur

- `test_cleanroom_provenance.py`: memindai `src/` dan `tests/`. Gagal jika ada nama atau path dari
  proyek rujukan yang dikarantina (`03-catatan-provenance.md`). Pola pencarian dirakit dari potongan
  string agar file test ini sendiri tidak memicu kegagalan.
- `test_dependency_licenses.py`: gagal jika dependensi yang terpasang berlisensi GPL, LGPL, atau
  AGPL (NFR-09).
- `test_no_float_in_finance.py`: untuk saat ini memeriksa `journal/decimal_codec.py`. Nanti
  diperluas ke `risk/` dan `oms/`.

## Kriteria penerimaan F0-B

- [x] CI hijau: ruff, pyright strict, pytest, test arsitektur (gerbang lokal 2026-11-11 di `chore/housekeeping-gaps`: ruff, ruff format, pyright strict, pytest 3667 lulus termasuk `tests/architecture/`).
- [x] Coverage `src/taos` ≥ 80% (94%, 2026-11-11; dipaksa `fail_under` dan
      `scripts/check_coverage.py`).
- [x] `taos init demo` lalu `taos doctor --profile demo` lulus di `TAOS_HOME` sementara
      (`tests/integration/test_doctor.py::test_fresh_profile_passes_with_warning_for_missing_secret`).
- [x] Test redaksi rahasia lulus untuk semua handler log (tiga handler di `obs/logging.py`:
      `tests/integration/obs/test_logging_files.py::test_registered_secret_never_reaches_any_log_file`).
- [x] Migrasi idempoten; constraint dan Decimal codec teruji (`tests/integration/journal/test_db.py`,
      `tests/unit/journal/test_decimal_codec.py`).
- [x] Tidak ada test yang menulis ke `~/.taos` (fixture autouse `_isolated_taos_home` di
      `tests/conftest.py` mengarahkan `TAOS_HOME` ke folder sementara).
