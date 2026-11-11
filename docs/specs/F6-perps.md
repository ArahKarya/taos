# Spesifikasi F6 — Perps (Hyperliquid, paper dulu)

Spesifikasi mandiri untuk sesi coding F6. Baca file ini dan `CLAUDE.md`. Rujukan PRD hanya bila
perlu: FR-VEN-04, 8.2 (R10–R12), 9 (mode), 10 (skema `positions`).

## Tujuan

Profil `paper` bisa men-trade **perpetual futures** dengan leverage, long dan short. Funding,
harga likuidasi, dan stop/TP disimulasikan dengan data pasar publik Hyperliquid. Risk Engine
menegakkan R10–R12 untuk perps. Seluruh jalur yang sekarang mengasumsikan "hanya long" (OMS,
guardian, kill/panic, runner, tool trade) menangani short dengan benar.

**Di luar cakupan F6 (keputusan B33):**
- koneksi trading sungguhan ke Hyperliquid (testnet maupun mainnet), juga shadow/live_micro perps;
- signer wallet/agent key.

Itu fase lanjutan setelah paper perps terbukti.

**Kriteria penerimaan fase:**
- Skenario paper perps lulus sebagai test integrasi:
  - long dan short dengan stop;
  - funding tercatat di PnL;
  - order yang melanggar R11/R12 ditolak;
  - posisi yang tersentuh harga likuidasi dilikuidasi oleh simulasi;
  - kill/panic menutup short;
  - backtest perps.
- Tidak ada regresi spot (semua test spot tetap hijau).

## Keputusan F6 (operator, 2026-11-11)

1. **B33 Paper dulu.** Simulasi lengkap di paper venue; koneksi Hyperliquid sungguhan ditunda.
2. **B34 CCXT** untuk koneksi Hyperliquid nanti (lisensi MIT, pola adapter sama dengan Binance).
   Data pasar publik paper diambil lewat endpoint mentah `info` (angka sebagai string, tanpa
   float; aturan #3).
3. **B35 Leverage maks 3x, margin isolated.**
   - Leverage maks 3x sesuai B11, sebagai default `risk.max_leverage`.
   - Margin dihitung per posisi, sehingga rugi satu posisi tidak memakai margin posisi lain.
4. **B36 Short diizinkan.**
   - Qty posisi bertanda: > 0 long, < 0 short.
   - Stop short berada **di atas** harga masuk; menutup short = beli `reduce_only`.

## Model domain

- `VenueConfig.market: perp`. Profil perps memakai mata uang dasar `USDC`.
- **Posisi:**
  - `qty` bertanda;
  - `leverage` diambil dari intent pembuka;
  - `margin` = notional masuk / leverage;
  - `liquidation_price` (isolated) = `entry × (1 − 1/lev + mm)` untuk long, dan `entry × (1 + 1/lev − mm)` untuk short. `mm` = maintenance margin rate per aset dari metadata Hyperliquid (fallback 0.5%).
- **Funding:** dibayar per jam.
  - Rumusnya `posisi × mark × funding_rate`. Long membayar bila rate positif, short menerima.
  - Funding dicatat sebagai baris `funding` di journal dan masuk PnL terealisasi posisi.
- **Ekuitas perps** = saldo USDC + PnL belum terealisasi (berdasarkan mark), dikurangi funding yang belum dibayar.

## F6-1 Domain, skema, short di OMS

- Migrasi trades:
  - kolom `positions.margin`;
  - tabel `funding_payments`;
  - `positions.side` diturunkan dari tanda qty;
  - `trades` mencatat sisi.
- `apply_fill` untuk qty bertanda: menambah, mengurangi, atau membalik posisi. Membalik posisi ditolak: tutup dulu baru buka arah lain.
- Stop proteksi untuk short adalah `stop_market` **buy** `reduce_only` di atas harga masuk.
- Guardian memicu exit short saat harga **naik** ke stop.
- `close_position`, kill, dan panic menutup short dengan beli `reduce_only`.

## F6-2 Paper perps venue

- `PaperPerpVenue`:
  - margin isolated, saldo USDC, fill dari order book publik, fee taker/maker Hyperliquid (bps);
  - stop dan TP native: `stop_market`/`take_profit_market` `reduce_only`.
- Funding tiap jam memakai rate dari data publik.
- Mesin likuidasi paper: bila mark menyentuh harga likuidasi, posisi ditutup paksa di harga likuidasi, margin hangus, dan dicatat sebagai event `liquidation`.

## F6-3 Data pasar Hyperliquid (publik)

- `HyperliquidPublicSource`, sebuah `MarketDataSource` lewat endpoint `info`:
  - candle, mark price, funding rate, maintenance margin, dan lot/tick per aset;
  - simbol gaya CCXT `BTC/USDC:USDC`.
- Toolset `market` mendapat `get_funding`.

## F6-4 Risk Engine perps

- **R10 perps:** committed notional gross ≤ 100% ekuitas.
- **R11:** leverage efektif kumulatif (notional terikat / ekuitas) ≤ `risk.max_leverage` (3).
- **R12:** jarak harga masuk ke harga likuidasi ≥ `risk.liquidation_atr_mult` × ATR harian (3×).
- Stop wajib di sisi yang benar: short di atas, long di bawah.
- R8/R9/R19 menghitung notional dan risiko short dengan benar.

## F6-5 Strategi dan tool

- Sinyal strategi boleh `short` bila `market: perp`. Runner membuka short dan keluar saat kondisi berbalik.
- `propose_order` menerima `leverage` (≤ batas profil) untuk perps.
- Backtest mendukung perps: funding historis bila tersedia, atau 0 dengan catatan.

## F6-6 Penerimaan

- Skenario paper perps (kriteria di atas) sebagai test integrasi.
- Profil contoh `hl-perps-paper` di runbook.

## Kriteria penerimaan F6

- [x] CI (lokal) hijau. `risk/` dan `oms/` ≥ 95% (96%). Semua test spot lama tetap lulus.
- [x] Tidak ada float pada harga, qty, margin, funding, maupun harga likuidasi.
- [x] Review silang B15 untuk setiap PR yang menyentuh `risk/` atau `oms/` (#110, #112).
