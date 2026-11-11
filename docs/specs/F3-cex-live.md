# Spesifikasi F3 — CEX live (Binance spot)

Spesifikasi mandiri untuk sesi coding F3. Baca file ini dan `CLAUDE.md`. Rujukan PRD hanya bila
perlu: bagian 6.4 (FR-VEN), 6.6 (FR-OMS), 9 (jalur rilis), 13, dan skenario S6.

## Tujuan

Akun Binance spot sungguhan di belakang Risk Engine dan OMS yang sama dengan paper: adapter venue
live, mode **shadow** (intent dihitung dari akun live tetapi tidak dikirim) dan **live_micro**
(modal kecil, batas penuh), rekonsiliasi berkala, dan cara menjalankannya 24/7 di Raspberry Pi.

**Di luar cakupan F3:** Bybit/OKX/Indodax/Tokocrypto (issue terpisah setelah Binance stabil),
daemon + RPC + Telegram + dead-man notification (F4, keputusan B21), mode `live` penuh (butuh T3
modal live), perps (F6).

**Kriteria penerimaan fase (PRD 13):**
- shadow 7 hari bersih di Binance;
- rekonsiliasi tiap 60 detik lulus dengan fee base-asset dan dust;
- stop proteksi terpasang ≤ 10 detik setelah fill di testnet;
- S6 (crash setelah kirim, restart) lulus di testnet;
- live_micro tanpa insiden.

## Keputusan F3 (operator, 2026-11-08)

1. **B19 Lokasi:** shadow dan live berjalan di **Raspberry Pi 5 di rumah**, bukan VPS. `api.binance.com`
   diblokir DNS di Indonesia; jalur jaringan (resolver DNS lain/VPN) diatur operator di level Pi.
   TAOS hanya menyediakan base URL yang bisa diatur dan pemeriksaan konektivitas di `taos doctor`,
   tanpa mekanisme mengakali blokir di dalam kode. Kepatuhan regulasi tetap tanggung jawab operator
   (PRD 15). Stop native Binance tetap melindungi posisi saat Pi mati.
2. **B20 Testnet dulu:** operator membuat kunci **Binance Spot Testnet** (`testnet.binance.vision`).
   Adapter dikembangkan dengan test tiruan; uji stop ≤ 10 detik dan S6 dijalankan di testnet
   sebelum shadow di akun asli.
3. **B21 Dead-man ditunda ke F4** (Telegram). Selama F3 operator memantau manual; mitigasi: stop
   native wajib di Binance spot, dan `taos run` dijalankan oleh systemd dengan restart otomatis.
4. **CCXT (MIT)** untuk adapter, sesuai B18. Hanya modul sinkron; versi dikunci di `uv.lock`.

## Struktur yang dibuat

```
src/taos/venues/binance.py      # adapter Venue via CCXT: aturan, saldo, order, fill, stop native
src/taos/venues/shadow.py       # pembungkus: baca dari akun live, place() tidak pernah mengirim
src/taos/live_runtime.py        # perakitan runtime shadow/live_micro (padanan build_paper_runtime)
src/taos/oms/reconcile.py       # diperluas: loop 60 detik, order venue vs journal, saldo eksternal
deploy/taos-run@.service        # unit systemd untuk Pi (restart otomatis, user non-root)
docs/runbook-pi.md              # pasang di Pi, kunci API, jaringan, upgrade, pemulihan
```

## F3-1 Adapter Binance spot

- Mengimplementasikan kontrak `Venue` (`venues/base.py`) di atas CCXT `binance` (spot), dengan
  `testnet: true` → `testnet.binance.vision`; base URL bisa diganti di config.
- `market_rules` dari `exchangeInfo` (tick, lot, min qty, min notional) dan **tipe order yang
  diizinkan per simbol**. `capabilities().native_stop` hanya benar bila `STOP_LOSS_LIMIT` (atau
  `STOP_LOSS`) tersedia untuk simbol itu; jika tidak, stop guardian yang menjaga (FR-OMS-06).
  Stop limit memakai harga limit di bawah trigger dengan buffer `emergency_slippage_pct`.
- `place` memakai `newClientOrderId` = `client_order_id` OMS (idempotensi FR-OMS-02); duplikat dari
  venue dipetakan ke order yang sudah ada, bukan error.
- `fetch_fills` dari `myTrades` per simbol allowlist, termasuk fee dan aset fee (base-asset fee,
  BNB). Fee BNB dicatat apa adanya; PnL memakai nilai yang bisa dinilai (seperti sekarang).
- Klasifikasi error: jaringan/timeout/429/5xx/`-1021` (timestamp) = transient; saldo kurang,
  filter gagal, simbol tidak dikenal = permanen. Sinkron jam lewat `recvWindow` dan offset server.
- **FR-VEN-06:** saat start, kunci diperiksa lewat endpoint pembatasan API; izin withdraw atau
  pemeriksaan gagal = runtime tidak start, kecuali `withdraw_permission_acknowledged: true`.
  Testnet tidak mendukung pemeriksaan ini, sehingga dilewati dengan peringatan.
- Rahasia `BINANCE_API_KEY`/`BINANCE_API_SECRET` hanya lewat `taos.config.secrets`; CCXT tidak
  boleh mencetaknya (verbose mati, error dibersihkan sebelum log).
- **Selesai jika:** test kontrak venue yang sama dengan paper lulus di atas transport tiruan
  (respons Binance terekam, bukan jaringan); `taos doctor` menampilkan konektivitas, selisih jam,
  izin withdraw, dan dukungan stop per simbol.

## F3-2 Mode shadow dan live_micro

- `mode: shadow`: snapshot risk memakai saldo dan posisi **akun live**; intent melewati Risk Engine
  dan dicatat; `ShadowVenue.place` tidak mengirim apa pun, order berakhir `EXPIRED` dengan payload
  `{"shadow": true, ...}`. Posisi live tidak berubah, jadi shadow menguji keputusan, bukan fill.
- Profil shadow berjalan berdampingan dengan profil paper yang sama strateginya; `taos report
  --compare <profil-paper>` membandingkan sinyal, keputusan risk, dan alasan penolakan.
- `mode: live_micro`: order sungguhan, batas `max_micro_order_usd` dan `micro_asset_exposure_pct`
  (sudah ada di R8/R9), modal default USD 300 (B13).
- `taos run` menerima `shadow` dan `live_micro`; `live` tetap ditolak sampai T3 diputuskan.
- `taos profile promote <profil>` (PRD 9): menampilkan metrik syarat naik mode dan meminta
  konfirmasi; tidak pernah otomatis naik.
- FR-EVAL-04 (`src/taos/promote_eval.py`): promote juga menampilkan metrik FR-EVAL-02 per strategi
  (dihitung `taos report`), buy & hold, dan versi `script` berdampingan dari `--script-profile`
  bila tercatat; strategi `llm_filter`/`llm_full` yang tidak mengalahkannya setelah biaya (atau
  tanpa baseline tercatat) diberi `WARNING`. Peringatan tidak mengubah syarat di atas.
- FR-JRN-04 (`src/taos/browse/`): `taos journal search|export` hanya baca (`mode=ro`), CSV/Parquet,
  Decimal sebagai teks, waktu ISO UTC, kolom stabil, rahasia disensor. Lihat `docs/runbook-pi.md`.
- **Saldo operator (B22) dan ekuitas (B23):** saldo akun sebelum TAOS dicatat sebagai baseline
  milik operator (modal `equity_allocation` dikecualikan); penutupan dan stop hanya memakai koin
  milik TAOS; ekuitas = alokasi + PnL TAOS, dibatasi nilai koin milik TAOS. Setelah deposit atau
  penarikan aset base: `taos baseline --profile <p> [--accept --yes]` (menolak bila koin TAOS
  hilang di luar TAOS). Deposit mata uang dasar tidak memblokir (hanya ekuitas yang dibatasi
  alokasi). Start live pertama hanya di journal tanpa order/posisi.
- **Selesai jika:** shadow tidak pernah memanggil endpoint order (test: transport tiruan menolak
  setiap POST order); live_micro menolak order di atas batas micro; promote meminta konfirmasi.

## F3-3 Rekonsiliasi live dan S6

- Loop rekonsiliasi tiap 60 detik di runtime live: saldo base vs posisi + dust; order terbuka di
  venue vs journal (order venue tanpa catatan = mismatch, tidak diadopsi diam-diam); fill yang
  terlewat disinkronkan.
- Saldo eksternal (deposit/penarikan operator di luar TAOS) tidak pernah diadopsi sebagai posisi;
  mismatch membuat R5 menolak order pembuka sampai operator menyelesaikan (`taos status` menampilkan
  selisihnya).
- Panggilan jaringan venue tidak dilakukan di dalam transaksi journal.
- Sinkron OMS berkala (maks. 3 detik, sepertiga `stop_attach_timeout_s`): fill, status order, dan
  verifikasi stop native. Tanpa ini guardian menganggap stop tidak terverifikasi dan menutup posisi
  setelah batas waktu (ditemukan saat uji S6 di testnet). Di paper, loop ini juga memanggil
  `process_market` agar stop dan limit paper terpicu.
- Order manual operator (tanpa awalan `taos-`) tidak dianggap mismatch (B22); order ber-awalan
  `taos-` yang tidak dikenal journal, dan order aktif di journal yang tidak terbuka di venue, adalah
  mismatch.
- **Selesai jika:** S6 (crash setelah kirim, restart, order diadopsi tanpa kirim ulang) lulus di
  testnet; stop terpasang ≤ 10 detik setelah fill di testnet; rekonsiliasi lulus dengan fee
  base-asset dan dust.

## F3-4 Raspberry Pi

- `deploy/taos-run@.service`: `taos run --profile %i` sebagai user khusus, `Restart=on-failure`,
  `TAOS_HOME` di disk Pi, log ke journald selain berkas profil.
- `docs/runbook-pi.md`: instalasi uv, kunci API (tanpa izin withdraw, IP whitelist bila memungkinkan),
  catatan jaringan B19, cara kill/panic dari SSH, upgrade, dan pemulihan setelah listrik padam.
- **Selesai jika:** runbook diuji di Pi dengan profil testnet: restart Pi → `taos run` hidup lagi,
  rekonsiliasi bersih, posisi tetap terlindungi.

## Kriteria penerimaan F3

- [x] CI hijau; coverage `venues/` ≥ 90%, `risk/` dan `oms/` tetap ≥ 95% (93%; 98% dan 96%,
      2026-11-11; ambang risk/oms kini dipaksa `scripts/check_coverage.py`).
- [x] Tidak ada test yang memanggil Binance sungguhan; uji testnet hanya manual atau dengan flag
      (penjaga jaringan autouse `tests/conftest.py` + `tests/network_guard.py`: connect/DNS non-loopback menggagalkan test, diuji `tests/unit/test_network_guard.py`; suite penuh lulus dengan penjaga aktif; test sungguhan hanya `tests/network/` bertanda `network`, dilewati default).
- [x] Testnet: stop ≤ 10 detik, S6 lulus (uji manual di testnet, tercatat di commit `b882307`
      (#58): order diadopsi tanpa kirim ulang, stop 3,92 s setelah restart; versi otomatis
      `test_s6_restart_adopts_sent_order_and_protects_it`).
- [ ] Shadow 7 hari bersih di akun asli (berdampingan dengan paper). — **terblokir**: butuh akun
      asli dan waktu berjalan; operator belum punya dana.
- [ ] live_micro berjalan tanpa insiden sampai operator puas. — **terblokir**: butuh dana dan
      shadow 7 hari lebih dulu.
