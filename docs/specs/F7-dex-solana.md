# Spesifikasi F7 — DEX, Solana + Jupiter dulu

Spesifikasi mandiri untuk sesi coding F7. Baca file ini dan `CLAUDE.md`. Rujukan PRD hanya bila
perlu: FR-VEN-05, FR-SEC-04, FR-OMS-06, tabel roadmap F7.

## Tujuan

Profil `paper` bisa men-trade **token spot di Solana lewat Jupiter** dengan harga eksekusi dari
quote Jupiter yang nyata, stop dijaga stop guardian. Penandatanganan transaksi Solana dilakukan
oleh **proses signer terpisah** yang menolak transaksi di luar kebijakan. Jalur signer → kirim →
konfirmasi terbukti di **devnet** tanpa dana.

**Di luar cakupan F7 (B41/B45):** EVM/Uniswap (tahap sesudahnya), swap live di mainnet (butuh
dana), short/leverage di DEX (spot long saja, B44).

## Keputusan (2026-11-11)

1. **B41 Solana + Jupiter dulu.**
2. **B42 Paper DEX dengan quote Jupiter nyata.** API publik Jupiter
   `https://lite-api.jup.ag/swap/v1/quote` (tanpa kunci; angka berupa string → `Decimal`, aturan #3).
   Candle untuk strategi/ATR dari pasar acuan Binance publik yang dipetakan per token.
3. **B43 Signer terpisah** (FR-SEC-04). Kunci wallet hanya dibaca proses `taos signer`.
4. **B44 Stop guardian**, spot long saja.
5. **B45 Devnet** hanya untuk menguji jalur signer (transfer SOL devnet ke alamat sendiri).

## Model data

- **Registry token** di config profil, per venue DEX:
  ```yaml
  venues:
    jup:
      type: paper
      chain: solana          # penanda DEX; `market` tetap spot (lihat catatan di bawah)
      tokens:
        SOL:  {mint: So11111111111111111111111111111111111111112, decimals: 9, reference: SOL/USDT}
        USDC: {mint: EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v, decimals: 6}
  ```
  Catatan implementasi F7-1 (#128): penanda DEX adalah `chain: solana`, bukan nilai baru
  `market: dex`. `market` dibaca Risk Engine (R6/R10); DEX = spot long saja (B44), jadi nilai
  baru hanya akan mengubah perilaku risk/oms tanpa manfaat. Field tambahan venue DEX:
  `slippage_bps`, `quote_notional`, `book_multiples`, `quote_ttl_s`, `priority_fee_lamports`.
  Review #132: API quote gratis ~5 permintaan/10 s dibagi jalur feed (3) dan order (2, tidak
  pernah menunggu); config wajib satu simbol per venue Jupiter, `quote_ttl_s` >= 10, book satu
  level, dan batas basi risk/guardian cukup longgar untuk quote ter-cache. Keterbatasan yang
  disengaja: bid = quote jual round-trip (stop guardian terpicu ~setengah spread lebih awal),
  kedalaman R13 = ukuran ladder (bukan kedalaman pool), ExactOut (beli) lebih sering tanpa rute.
  Simbol TAOS `SOL/USDC`. Mint, desimal, dan acuan candle wajib eksplisit (allowlist mint: token
  yang tidak terdaftar ditolak). `base_currency` profil = quote token (USDC).
- **Jumlah on-chain** = bilangan bulat unit terkecil (lamport / 10^decimals). Konversi
  `Decimal` ↔ unit selalu eksak; qty dibulatkan ke bawah ke unit terkecil.

## F7-1 — Data Jupiter dan paper DEX

- `marketdata/jupiter.py` `JupiterQuoteSource`: `quote(symbol)` (bid/ask dari quote jual/beli
  ukuran acuan), `order_book` sintetis dari beberapa ukuran quote (supaya R13 likuiditas punya
  data), `candles` diteruskan ke sumber acuan (Binance publik) dengan simbol acuan, `market_rules`
  dari registry (lot = 10^-decimals, tick wajar, min notional dari config).
  Retry 429/5xx; tanpa float; timeout.
- `venues/paper_dex.py` `PaperDexVenue`: order market saja (swap); fill dihitung dari quote
  Jupiter untuk ukuran order yang sebenarnya (`outAmount`, `priceImpactPct`), slippage dibatasi
  `slippageBps` dari config/R7; fee jaringan Solana (lamport tetap + prioritas) dicatat sebagai
  fee dalam SOL atau dikonversi ke quote — pilih satu, dokumentasikan. Tanpa stop native
  (`native_stop=False`) → stop guardian. Short ditolak.
- Runtime paper memilih sumber/venue ini bila `market: dex`. Backtest memakai candle acuan dan
  fee/slippage konstan (catat di notes bahwa price impact Jupiter historis tidak tersedia).

## F7-2 — Signer terpisah

- `taos signer --profile <p>`: proses sendiri (unit systemd terpisah), membaca kunci dari file
  kunci signer (izin 600, bukan `.env` agent), mendengarkan Unix socket di folder profil (izin
  600). Agent/OMS hanya mengirim transaksi yang belum ditandatangani + konteks yang dinyatakan
  (`input_mint`, `output_mint`, `in_amount` maksimum, `min_out_amount`).
- **Kebijakan** (ditegakkan signer, bukan klien):
  - setiap instruksi tingkat atas memakai program dalam allowlist (Jupiter aggregator, Compute
    Budget, Associated Token Account, Token/Token-2022 untuk wrap/unwrap, System hanya untuk
    wrap SOL ke ATA wSOL milik sendiri);
  - fee payer = wallet signer; tidak ada transfer SOL/token ke akun yang bukan milik wallet itu
    pada instruksi tingkat atas; `CloseAccount` hanya ke wallet sendiri;
  - mint input/output dalam allowlist registry; nilai `in_amount` ≤ batas per transaksi dan per
    hari (dalam quote token, dari config signer);
  - batas compute unit price (fee prioritas) maksimum;
  - transaksi yang tidak bisa didekode = tolak.
- Setiap keputusan signer dicatat (journal signer sendiri, tanpa kunci): diterima/ditolak + alasan.
- Test: transaksi di luar kebijakan ditolak (program asing, transfer ke pihak lain, mint asing,
  nilai melewati batas, fee payer lain, dekode gagal); kunci tidak pernah muncul di log/respons.

## F7-3 — Venue Solana live, devnet, penerimaan

- `venues/solana_dex.py`: minta transaksi swap ke Jupiter (`/swap/v1/swap`), kirim ke signer,
  kirim ke RPC Solana, konfirmasi, baca fill dari perubahan saldo token di metadata transaksi
  (pre/post token balances) — sumber kebenaran fill, bukan quote. Idempotensi: signature
  transaksi = id order venue; status tidak pasti → cek signature, jangan kirim ulang swap baru
  sebelum blockhash transaksi lama kedaluwarsa.
- Devnet: `taos signer` + uji jalur transfer SOL devnet ke diri sendiri (faucet gratis).
- Penerimaan: skenario paper DEX (masuk, stop guardian menutup saat harga turun, panic), signer
  menolak di luar kebijakan, jalur devnet (ditandai test jaringan, dilewati di CI).
- Runbook: profil `jup-paper`, `taos signer`, batas signer, catatan bahwa stop DEX hanya bekerja
  selama Pi hidup.

Catatan implementasi F7-3 (#130):
- Config: `type: solana` + `chain: solana` (hanya `live_micro`), `cluster` devnet default (mainnet
  harus ditulis eksplisit; genesis hash RPC dicek saat start), `rpc_url`/`rpc_url_env` opsional (field `rpc_url` dipakai bersama venue EVM), URL Jupiter =
  `base_url` (sama dengan paper DEX), `priority_fee_lamports` = batas atas fee prioritas,
  `confirm_timeout_s`, `live_swaps_acknowledged`.
- Swap live hanya bila `signer.allow_swap` DAN `live_swaps_acknowledged` (B45); selama mati, venue
  menolak setiap order tanpa jaringan dan panic melaporkan bahwa posisi DEX ditutup manual.
- Idempotensi: tabel `solana_swaps` (migrasi 0008) per `client_order_id`, signature/blockhash/
  lastValidBlockHeight ditulis SEBELUM kirim. Selama ada swap yang belum pasti, order lain ditolak
  `VenueBackoffError`; swap baru hanya setelah EXPIRED/FAILED (atau penolakan kirim yang
  `safe_to_rebuild`).
- Beli = ExactIn token quote sebesar `qty x ask ter-cache` (signer hanya menerima exact-in); qty
  yang diterima bisa sedikit berbeda dari qty order dan dicatat apa adanya dari saldo transaksi.
- Sisa review keamanan: saldo = satu `getMultipleAccounts` (wallet + ATA Token/Token-2022 per mint
  terdaftar, wSOL di ATA = SOL; `venues/solana_wallet.py`); fee transaksi FAILED dicatat di baris
  swap (lamport dari meta, kolom `fee_lamports`) dan **dibukukan OMS** (B56, lihat butir di bawah);
  fill dicek ulang di `finalized` (`venues/solana_finality.py`, migrasi 0009 kolom `finality`),
  fill yang hilang/berubah ditandai `suspect` + peringatan operator, journal tidak diubah;
  penolakan kirim `insufficient_funds` = order tetap SUBMITTED tanpa menunggu, peringatan
  operator, EXPIRED setelah blockhash kedaluwarsa.
- [x] Fee transaksi yang mendarat GAGAL masuk PnL (B56, celah audit): venue melaporkan
  `TxFeeEvent` (`venues/solana_tx_fees.py`: `meta.fee` lamport di finalized, batas 0..0,05 SOL,
  dinilai ke token quote dari harga ter-cache sumber fill sukses), OMS membukukannya sekali ke PnL
  terealisasi posisi simbolnya (`oms/tx_fees.py`, tabel `tx_fees` + `tx_fee_waivers` migrasi
  trades `0011`) sehingga masuk ekuitas live, R15/R16, `pnl_snapshots`, dan `taos report`. Tanpa
  harga/meta/final = tertunda: R5 menolak order pembuka, R15/R16 dan snapshot PnL tetap jalan,
  peringatan operator setelah 10 menit, `taos dex waive-fee` (operator) untuk fee yang tak akan
  terbaca. Transaksi yang tidak mendarat tidak dibebani. Paper DEX tidak mensimulasikan fee gagal
  (penolakannya terjadi sebelum swap). Test: `tests/integration/oms/test_tx_fees.py`,
  `tests/integration/venues/test_solana_tx_fees.py`, `tests/acceptance/test_s8_failed_tx_fee.py`,
  `tests/integration/test_dex_ops.py`.
- Devnet: `taos signer-selftest --profile <p>` (transfer_self). Test devnet sungguhan bertanda
  `network`, dilewati default. Runbook: `docs/runbook-solana-live.md`.

## F7-4 — Paper DEX EVM: Base + Uniswap v3 (B47, #136)

- `chain: base`; registry token memakai `address` (kontrak ERC-20, EIP-55) sebagai ganti `mint`.
  ETH native = WETH (`0x4200…0006`) untuk quote, dan WETH wajib terdaftar (gas dibayar ETH).
  Field venue EVM: `rpc_url` (default `https://mainnet.base.org`), `quoter_address` (default
  QuoterV2 resmi Base `0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a`), `fee_tiers`
  (default 500/3000; 100/10000 opsional). Field chain lain ditolak (`priority_fee_lamports` /
  `base_url` di Base; `rpc_url` / `quoter_address` / `fee_tiers` di venue non-EVM).
  Saat runtime membuat venue: tiap token harus punya kode kontrak dan `decimals()` = config.
- `marketdata/uniswap_v3.py`: `eth_call` QuoterV2 `quoteExact{Input,Output}Single` untuk semua
  tier + `eth_gasPrice` dalam satu batch JSON-RPC read-only (`eth_chainId` di batch pertama); ABI statis
  di-encode/decode tangan (keccak-256 sendiri, tanpa dependensi). Tier terbaik dipilih per quote.
  Impact = quote order vs quote acuan 1/100 ukuran di tier yang sama. Gas = (`gasEstimate` +
  21000) x `eth_gasPrice` dalam ETH (di bawah biaya nyata: overhead router dan fee L1 tidak
  termasuk).
- Logika bersama dengan Solana (termasuk semua perbaikan review #132): `marketdata/dex_budget.py`
  (budget dua jalur per penyedia), `marketdata/dex_quotes.py` (`QuoteLadderSource`: quote feed,
  `cached_quote`, book, candle acuan, stempel leg tertua), `venues/paper_dex.py` (`QuoteDexVenue`:
  potongan exit, jeda exit, gerbang impact, L1-L4; `PaperDexVenue` Solana = subkelas dengan fee
  lamport tetap), `config/validate_dex.py` (aturan per chain). Runtime/backtest: `runtime_dex.py`.
- Budget RPC publik Base (diukur review #136): penyedia membatasi ~25 ITEM JSON-RPC/s per IP, tiap
  item batch dihitung (`-32007` per item atau HTTP 429 objek tunggal). Budget klien 20 item/s =
  feed 10 + order 10, jalur berbobot jumlah item. Batas laju di item mana pun menggagalkan seluruh
  quote. Default Base `quote_ttl_s` 5, `fee_tiers` [500, 3000] (5 item/quote), book 1 level,
  `quote_notional` 500. Satu profil Base per IP (proses lain berbagi batas penyedia).
- Signer EVM dan venue live: tahap sesudahnya (butuh dana; tidak ada saran deposit).

## Kriteria penerimaan F7

- [ ] Paper DEX dengan quote Jupiter nyata berjalan end-to-end; guardian menutup posisi DEX saat
      stop tersentuh (test). — bagian test lulus
      (`tests/acceptance/test_s8_dex.py::test_paper_dex_entry_guardian_close_and_panic`, quote
      tiruan); jalan sungguhan dengan quote Jupiter publik **belum tercatat**.
- [x] Signer menolak transaksi di luar kebijakan (test); kunci tidak pernah di proses agent
      (`tests/acceptance/test_s8_dex.py::test_signer_refuses_out_of_policy_transactions_end_to_end`,
      `tests/unit/signer/`, `tests/architecture/test_signer_key_isolation.py`).
- [ ] Jalur devnet signer → kirim → konfirmasi lulus (manual/opsional, tanpa dana). — versi
      tiruan lulus (`test_s8_dex.py::test_transfer_self_devnet_flow_signs_sends_and_confirms`);
      run devnet sungguhan (`tests/network/test_devnet_selftest.py`, butuh operator menjalankan
      `taos signer` dengan SOL faucet) **belum tercatat**.
- [x] CI hijau; `risk/` dan `oms/` ≥ 95%; tanpa float; review silang B15 bila menyentuh
      `risk/`/`oms/` (gerbang lokal 2026-11-11 di `chore/housekeeping-gaps`: ruff, ruff format, pyright strict, pytest 3667 lulus termasuk `tests/architecture/`; `scripts/check_coverage.py`: risk 98,06%, oms 96,68%;
      `tests/architecture/test_no_float_in_finance.py`; tidak ada commit F7 (#125–#137) yang
      menyentuh `risk/`/`oms/` di riwayat kedua folder itu).
