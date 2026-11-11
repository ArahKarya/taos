# Spesifikasi F6L — Hyperliquid sungguhan (testnet dulu)

Spesifikasi mandiri untuk sesi coding F6L. Baca file ini dan `CLAUDE.md`. Fondasi perps sudah
ada dari F6 (`docs/specs/F6-perps.md`): qty bertanda, R10–R12, `PerpVenue`, paper perps, data
publik `marketdata/hyperliquid_public.py`. Rujukan PRD hanya bila perlu: FR-VEN-04, FR-VEN-06,
FR-VEN-07.

## Tujuan

Profil `live_micro` bisa men-trade perps di **Hyperliquid testnet** dengan order sungguhan: buka
long/short berleverage (isolated), stop native reduce-only, funding dan likuidasi tercatat,
rekonsiliasi posisi, dan dead-man switch. Semua lewat RiskEngine → OMS yang sudah ada.

**Di luar cakupan:** mainnet (tahap sesudah testnet terbukti), margin cross, proses signer
terpisah, DEX (F7 PRD).

## Keputusan (operator, 2026-11-11)

1. **B37 Testnet dulu.** Base URL testnet `https://api.hyperliquid-testnet.xyz`, mainnet
   `https://api.hyperliquid.xyz`. `venues.<nama>.testnet: true` memilih testnet; mainnet ditolak
   startup di F6L (error jelas: "mainnet belum didukung").
2. **B38 API wallet (agent).** Rahasia di `.env` profil:
   - `HYPERLIQUID_ACCOUNT_ADDRESS`: alamat akun utama (publik, tapi tetap dari `.env`);
   - `HYPERLIQUID_API_WALLET_KEY`: private key API wallet yang disetujui akun itu.
   Startup memverifikasi (FR-VEN-06): alamat dari kunci **berbeda** dari akun utama, dan terdaftar
   sebagai agent akun itu (endpoint `info`, tipe `extraAgents` atau `userRole`). Gagal verifikasi =
   tidak start, kecuali `withdraw_permission_acknowledged: true`. Private key utama tidak pernah
   diminta. Kunci tidak boleh muncul di log, error, repr, atau hasil tool.
3. **B39 Langsung live_micro di testnet.** Profil dengan venue Hyperliquid `testnet: true` boleh
   berada di `live_micro` tanpa riwayat shadow; mainnet tetap wajib shadow dulu (nanti).
4. **B40 Dead-man switch.** `scheduleCancel` diperbarui berkala (mis. tiap 60 s, tenggat 3 menit).
   Bila Pi mati, order pembuka dibatalkan venue. Bila venue ikut membatalkan stop, startup memasang
   ulang stop proteksi dari journal sebelum order baru diizinkan. Batas venue (jumlah pemicu per
   hari, tenggat minimum) dihormati; kegagalan heartbeat = peringatan, bukan crash.

## Aturan teknis Hyperliquid yang wajib ditegakkan

- **Tanpa float** (aturan #3). Method terpadu CCXT mengembalikan float: baca nilai dari string
  mentah (`info`) atau endpoint `info` lewat `parse_float=Decimal`; kirim harga/qty sebagai string
  dari `Decimal`. Pola sama dengan `venues/binance.py`.
- **Simbol** gaya CCXT `BTC/USDC:USDC` → coin `BTC` → indeks aset dari `meta`.
- **Harga:** maks 5 angka penting DAN maks `6 - szDecimals` desimal. Pembulatan ke arah aman
  (`domain/rounding.py`: jual naik, beli turun; stop terpicu lebih awal). **Qty:** kelipatan
  `10^-szDecimals`.
- **Order market** tidak ada di Hyperliquid: kirim limit IOC dengan harga agresif (mid ±
  `emergency_slippage_pct`/batas slippage profil), dibulatkan sesuai aturan harga.
- **Leverage** dipasang lewat aksi `updateLeverage` (isolated, `isCross: false`) sebelum order
  pembuka bila berbeda dari posisi; Hyperliquid hanya menerima leverage **bilangan bulat**:
  leverage non-bulat ditolak adapter (VENUE_REJECTED dengan alasan jelas).
- **Stop native:** order trigger `{"trigger": {"isMarket": true, "triggerPx": ..., "tpsl": "sl"}}`
  dengan `reduceOnly: true`.
- **Client order id:** `cloid` Hyperliquid = 16 byte hex (`0x` + 32 hex). Turunkan deterministik
  dari `client_order_id` TAOS (mis. sha256[:16]) agar query ulang setelah restart tetap cocok.
  Idempotensi: sebelum `place`, tanyakan `orderStatus` cloid itu (pelajaran Binance review #60).
- **Kepastian penolakan:** hanya penolakan pasti (margin kurang, ukuran/harga tidak valid, aset
  salah) yang final; error jaringan/timeout = status tidak pasti → OMS menanyakan ulang lewat cloid.
- **Fill:** `userFillsByTime`; ID fill unik (`tid`/hash). Fill likuidasi ditandai field
  `liquidation`. Fee dalam USDC.
- **Funding & likuidasi** sebagai `PerpEvent` (`fetch_perp_events`): `userFunding` dan fill
  likuidasi; ID event stabil (idempoten saat sync diulang).
- **Posisi** (`perp_positions`): `clearinghouseState.assetPositions` → `VenuePosition` (qty
  bertanda dari `szi`, `entryPx`, margin, leverage). Rekonsiliasi OMS yang sudah ada membandingkan
  dengan journal.
- **Saldo** (`balances`): USDC dari `clearinghouseState` (`withdrawable` = free; margin terpakai =
  locked).
- **Kapabilitas:** `VenueCapabilities(native_stop=True, reduce_only_native=True,
  cancel_on_disconnect=True, perp=True)`.

## Pembagian issue

- **F6L-1 — adapter `venues/hyperliquid.py`.** `HyperliquidVenue` (Venue + PerpVenue) di atas
  `ccxt.hyperliquid`, plus `schedule_cancel(deadline: datetime | None)`. Test dengan klien tiruan
  (tanpa jaringan), bentuk respons mengikuti API nyata.
- **F6L-2 — konfigurasi, kunci, dan keamanan.** `venues/hyperliquid_setup.py`: `build_client`,
  verifikasi agent wallet (FR-VEN-06), pemeriksaan live (konektivitas, saldo, aset di allowlist),
  integrasi `taos doctor`, aturan mode B39, validasi config (testnet wajib di F6L, `market: perp`).
- **F6L-3 — runtime, dead-man switch, penerimaan.** `build_live_runtime` untuk venue Hyperliquid
  (sumber data `HyperliquidPublicSource` testnet), loop heartbeat `scheduleCancel`, pemasangan
  ulang stop saat startup, uji penerimaan dengan klien tiruan, runbook profil `hl-testnet`.
- **F6L-4 — uji di testnet sungguhan** (operator membuat API wallet; kunci diisi operator di
  `.env` Pi, tidak lewat chat): stop native ≤ 10 detik, rekonsiliasi, dead-man switch.

## Kriteria penerimaan F6L

- [x] CI (lokal) hijau; tidak ada regresi spot/paper; `risk/` dan `oms/` ≥ 95% (95%, PR #124).
- [x] Tidak ada float pada harga, qty, margin, funding, harga likuidasi (uji arsitektur no-float mencakup modul Hyperliquid).
- [x] Kunci tidak pernah muncul di log/error/repr/hasil tool (test redaksi #118, #117, S7).
- [x] Review silang B15 untuk setiap PR yang menyentuh `risk/` atau `oms/` (#124; #123 juga direview walau hanya `venues/`).
- [ ] Uji testnet F6L-4 lulus dan dicatat di runbook — **ditunda** (#120): akun operator belum punya saldo testnet.
