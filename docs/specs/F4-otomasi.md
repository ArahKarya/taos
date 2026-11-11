# Spesifikasi F4 — Otomasi

Spesifikasi mandiri untuk sesi coding F4. Baca file ini dan `CLAUDE.md`. Rujukan PRD hanya bila
perlu: 6.12 (FR-SCH), 6.13 (FR-GW), 6.15 (FR-CLI), NFR-03, NFR-11, dan skenario S2/S3.

## Tujuan

`taos run` menjadi daemon yang bisa dikendalikan dan memberi kabar: CLI berbicara dengan daemon
lewat RPC lokal, operator mengendalikan dan menerima notifikasi lewat Telegram, LLM tersedia lewat
9router di Pi, dan scheduler menjalankan job (termasuk mode monitor yang membangunkan agent hanya
bila ada perubahan berarti) tanpa eksekusi ganda.

**Di luar cakupan F4:** dead-man notification (ditunda lagi, B24), webhook masuk FR-GW-06,
dashboard web (F8), memori/skill/sub-agent (F5).

**Kriteria penerimaan fase (PRD 13):**
- scan terjadwal berjalan 72 jam tanpa job ganda;
- `/kill` dari Telegram ≤ 5 detik sampai order baru ditolak;
- S2 dan S3 lulus.

## Keputusan F4 (operator, 2026-11-09)

1. **B24 Dead-man ditunda lagi.** Pemantauan tetap manual (`taos status`). Mitigasi tetap: stop
   native wajib, systemd `Restart=on-failure`.
2. **B25 LLM lewat 9router di Pi.** Provider `openai_compat`, `llm.base_url:
   http://127.0.0.1:20128` (transport menambahkan `/v1/chat/completions`), kunci di `.env` profil
   sebagai `OPENAI_API_KEY`, diketik operator di Pi. Model dipilih dari daftar 9router. R17 menolak
   order pembuka bila ada pemakaian LLM tanpa harga di luar paper, jadi setiap model yang dipakai
   wajib punya entri `llm.pricing` (boleh 0 bila memang tidak berbayar).
3. **B26 RPC Unix socket dibangun sekarang** (FR-CLI-03). CLI memakai RPC bila daemon hidup;
   `kill`/`panic` tetap punya jalur darurat langsung bila daemon tidak menjawab.
4. **B27 Telegram lewat Bot API mentah dengan `httpx`** (library populer `python-telegram-bot`
   berlisensi LGPL, dilarang aturan #8). Short-poll `getUpdates` (koneksi panjang diputus jaringan
   rumah). `api.telegram.org` diblokir dari jaringan rumah Pi: sesuai B19, TAOS hanya menyediakan
   `gateway.telegram.base_url` yang bisa diatur; jalur jaringan urusan operator. Token bot di `.env`
   (`TELEGRAM_BOT_TOKEN`).

## Struktur yang dibuat

```
src/taos/rpc/        # server Unix socket di daemon + klien CLI (JSON per baris, izin 600)
src/taos/gateway/    # kontrak adapter, adapter Telegram (httpx), perintah, notifikasi
src/taos/scheduler/  # job (durasi/cron/sekali), ledger eksekusi, catch-up, mode monitor
```

## F4-1 RPC daemon

- `taos run` membuka `rpc.sock` di folder profil (izin 600, dihapus saat berhenti; socket basi
  dari proses yang mati dibersihkan karena `run.lock` tidak dipegang).
- Protokol: satu permintaan JSON per baris → satu jawaban JSON. Metode: `status`, `positions`,
  `pnl`, `kill`, `panic`, `resume`, `reconcile`. Tidak ada metode yang mengubah batas risiko,
  allowlist, config, atau kunci (aturan #2).
- `taos status/kill/panic/resume` memakai RPC bila daemon hidup; tanpa daemon, perilaku sekarang
  (baca DB / jalur darurat) tetap.
- `kill` lewat RPC dieksekusi di daemon tanpa antrian agent: kill switch aktif dan order penambah
  dibatalkan ≤ 5 detik (NFR-03).
- Batas waktu klien jelas; daemon yang tidak menjawab → jalur darurat untuk `kill`/`panic`.

## F4-2 LLM lewat 9router

- Config contoh dan `taos doctor --live` memeriksa endpoint (`/v1/models`), model ada di daftar,
  dan harga model terisi.
- Budget harian (NFR-11) ditegakkan sebelum membangunkan agent: lewat budget → agent tidak
  dibangunkan (kecuali giliran pengurang risiko), operator diberi notifikasi.

## F4-3 Gateway Telegram

- Kontrak adapter FR-GW-01; adapter Telegram dengan short-poll dan backoff.
- Hanya `allowed_user_ids` yang dilayani; pesan lain diabaikan dan dicatat (tanpa isi pesan).
- Perintah FR-GW-03: `/status`, `/positions`, `/pnl [periode]`, `/kill [venue]`,
  `/panic [venue]` dan `/resume [venue]` (konfirmasi kedua), `/strategies`, `/why <order_id>`.
  Teks bebas → giliran agent (balasan jelas bila LLM tidak dikonfigurasi).
- `/kill` dan `/panic` tidak lewat antrian agent (FR-GW-04).
- Token tidak pernah muncul di log/error (URL Bot API memuat token: diredaksi).

## F4-4 Notifikasi

- FR-GW-05: order terkirim/terisi, ditolak risk, kill switch aktif, stop gagal, guardian
  mengeksekusi, selisih rekonsiliasi, data stale lama, error venue beruntun, ringkasan harian.
- Tingkat `notify_level`; antrian keluar dengan batas laju Telegram; kegagalan kirim tidak pernah
  memblokir jalur trading.

## F4-5 Scheduler

- FR-SCH-01..05: jadwal durasi/cron/sekali dengan zona waktu eksplisit; `next_run_at` maju
  sebelum dispatch; ledger SQLite menolak slot ganda; catch-up setengah periode (maks 2 jam).
- Mode monitor (FR-SCH-03): skrip murah meng-hash data; agent dibangunkan hanya bila perubahan
  melewati ambang, dengan diff disuntikkan ke prompt.
- Job skrip-saja: laporan harian (lewat gateway), evaluasi mingguan (FR-EVAL-05).

## F4-6 Penerimaan

- S2 (harga turun cepat → stop native/guardian tanpa LLM; ambang volatilitas membangunkan agent;
  rugi harian −3% → kill switch + notifikasi) dan S3 (`/kill` ≤ 5 detik; `/panic` walau feed macet)
  sebagai test integrasi.
- 72 jam di Pi tanpa job ganda (ledger diperiksa).

**Status (10 Nov 2026):** S2 dan S3 = `tests/acceptance/`. S2 menemukan bug: R15/R16 hanya aktif
saat ada order baru (#85, diperbaiki: pemeriksaan tiap snapshot PnL). Uji 72 jam dimulai di Pi
10 Nov 10:07 WIB (profil binance-testnet, shadow); diperiksa dengan
`taos jobs --profile binance-testnet` (`duplicate slots: 0`, tanpa run `running` macet).

## Kriteria penerimaan F4

- [x] CI (lokal) hijau; coverage `rpc/`, `gateway/`, `scheduler/` ≥ 90%; `risk/` dan `oms/` ≥ 95%
      (92%, 94%, 92%; 98% dan 96%, 2026-11-11; ambang risk/oms kini dipaksa `scripts/check_coverage.py`).
- [x] Tidak ada test yang memanggil Telegram atau 9router sungguhan (penjaga jaringan autouse `tests/conftest.py` + `tests/network_guard.py`: connect/DNS non-loopback menggagalkan test, diuji `tests/unit/test_network_guard.py`; suite penuh lulus dengan penjaga aktif; test sungguhan hanya `tests/network/` bertanda `network`, dilewati default; Telegram lewat
      `tests/integration/gateway/fake_telegram.py`).
- [ ] S2 dan S3 lulus; 72 jam tanpa job ganda. — S2/S3 lulus (`tests/acceptance/test_s2_fast_drop.py`,
      `test_s3_kill_panic.py`); **72 jam belum selesai** (mulai 10 Nov 10:07 WIB, cek paling cepat
      13 Nov, #72).

## Tambahan pasca-F4 (11 Nov 2026): pemicu monitor lanjutan dan webhook masuk (B54)

FR-SCH-03 diperluas di luar harga, FR-GW-06 + FR-SEC-03 dibangun sesuai B54. Detail operator:
`docs/runbook-pi.md` (bagian "Pemicu monitor selain harga" dan "Webhook masuk").

- [x] Pemicu deterministik tanpa LLM: `funding_abs_gte` (perps), `balance_drop_pct`,
      `position_pnl_pct_lte/_gte`, `spread_pct_gte`, plus `cooldown`; semantik bangun, dedupe
      (baseline / edge-trigger level), dan agent-sibuk sama dengan `move_pct`
      (`tests/integration/scheduler/test_monitor_triggers.py`, `tests/unit/scheduler/test_triggers.py`).
- [x] Pemicu yang tidak mungkin bekerja di venue profil (funding di spot) = error config.
- [x] Prompt menyebut pemicu dan angkanya (Decimal), tanpa rahasia.
- [ ] Event on-chain: **di luar cakupan** (tidak ada sumber data murah); alternatifnya webhook dari
      layanan pemantau pihak ketiga.
- [x] Webhook mati secara default; `POST /webhook` saja; HMAC-SHA256 atas `timestamp.body` dengan
      `WEBHOOK_SECRET` (≥ 32 karakter) di `.env`, jendela replay + cache replay terbatas, batas laju
      per sumber dan global, batas body, Host allowlist, bind loopback/Tailscale saja
      (`tests/unit/webhook/`, `tests/integration/webhook/test_server.py`).
- [x] Webhook tidak pernah mencapai toolset trade atau mengubah state risiko: diuji ujung-ke-ujung
      dengan model yang mencoba `propose_order` (`order_intents`/`orders`/kill/`risk_state`/config
      tidak berubah; `tests/integration/webhook/test_safety.py`), dibuktikan dengan sabotase.
- [x] `note` diperlakukan sebagai teks tidak tepercaya (disaring + dipagari), tidak pernah dicatat.
- [x] Review keamanan B54 (M1–M3): evaluasi monitor lewat webhook hanya melapor (tidak memajukan
      state run terjadwal) dan wake yang tidak tersampaikan tidak dianggap ditangani; tenggat total
      per koneksi + batas per alamat (dashboard dan webhook); batas global hanya untuk permintaan
      ber-HMAC; sub-budget harian webhook, satu run aktif per pipeline, jalur agent webhook
      berprioritas rendah dengan budget dicek ulang saat mulai. Dibuktikan dengan sabotase.
- [ ] Uji nyata di Pi dengan pengirim sungguhan (relay di tailnet) — belum dilakukan.
