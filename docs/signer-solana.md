# Signer Solana (F7-2, FR-SEC-04, B43)

`taos signer --profile <p>` adalah proses terpisah (unit systemd sendiri) yang memegang kunci
wallet DEX. Proses agent/OMS tidak pernah memuat kunci; mereka hanya mengirim transaksi yang
belum ditandatangani lewat socket Unix dan menerima transaksi bertanda tangan atau penolakan.

## Berkas di profil

| Path | Isi | Izin |
|---|---|---|
| `signer/` | folder signer | 700 (ditolak bila group/other punya akses) |
| `signer/solana.key` | kunci wallet | 600, file biasa milik user (symlink ditolak) |
| `signer/signer.sock` | socket Unix | 600 |
| `signer/signer.db` | log keputusan (SQLite) | 600 |
| `signer/logs/` | log signer (terpisah dari log agent) | 700/600 |

Format kunci: string base58 dari secret 64 byte, atau array JSON 64 bilangan seperti keluaran
`solana-keygen new -o signer/solana.key`. Separuh publik harus cocok dengan secret. Isi file tidak
pernah muncul di error, log, jawaban, atau DB; semua bentuk teksnya didaftarkan ke redaksi log.

Socket yang sudah ada hanya diganti bila itu socket milik user yang sama dan tidak ada proses
yang mendengarkan; berkas lain atau signer yang masih hidup membuat start gagal.

## Config `signer:`

```yaml
signer:
  mints:                      # kosong = tolak semua
    SOL:  {mint: So11111111111111111111111111111111111111112, decimals: 9,
           max_in_per_tx: 0.05, max_in_per_day: 0.2}
    USDC: {mint: EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v, decimals: 6,
           max_in_per_tx: 10, max_in_per_day: 40}
  allowed_programs: [...]     # default: Jupiter v6, Compute Budget, ATA, Token, Token-2022, System
  max_compute_unit_price_micro_lamports: 1000000
  max_compute_unit_limit: 1400000
  request_timeout_s: 5
```

Batas dalam unit token (`Decimal`), per mint input, per hari UTC, dihitung ulang dari
`signer.db` (bertahan saat restart). Transaksi yang ditandatangani dihitung walau tidak jadi
dikirim (konservatif). `allowed_programs` hanya bisa mempersempit: program tanpa aturan di
signer tetap ditolak.

## Protokol (JSON per baris, satu permintaan per koneksi, maks 8 KB, timeout per koneksi)

- `{"op":"pubkey"}` → `{"pubkey":"<base58>"}`
- `{"op":"sign","tx":"<base64 VersionedTransaction>","context":{"purpose":"swap"|"transfer_self",
  "input_mint":..,"output_mint":..,"in_amount":"<u64>","min_out_amount":"<u64>"}}`
  → `{"signed_tx":"<base64>"}` atau `{"rejected":"<alasan>"}`

Klien: `taos.signer.client.SignerClient` (`for_profile(paths)`, `pubkey()`,
`sign(tx_b64, SignContext) -> str`; melempar `SignerRejectedError` / `SignerUnavailableError`).

## Kebijakan

Semua dicek pada instruksi tingkat atas; yang tidak dikenali ditolak.

1. Transaksi base64 valid, ≤ 1232 byte, pesan legacy atau v0; selain itu tolak.
2. Fee payer = wallet signer; tepat satu tanda tangan dibutuhkan.
3. Mint input/output terdaftar di `signer.mints`.
4. Program di `allowed_programs` dan punya aturan:
   - Compute Budget: hanya `SetComputeUnitLimit` (≤ batas) dan `SetComputeUnitPrice` (≤ batas),
     masing-masing paling banyak sekali.
   - System: hanya `Transfer` dari wallet; `swap` → ke ATA wSOL milik wallet (wrap, hanya bila
     input = wSOL, total ≤ `in_amount`); `transfer_self` → ke wallet sendiri, total = `in_amount`.
   - Associated Token: hanya `Create`/`CreateIdempotent` dengan payer = owner = wallet dan ATA
     milik wallet untuk mint terdaftar.
   - Token/Token-2022: hanya `SyncNative` (akun milik wallet), `CloseAccount` (akun milik wallet,
     sisa rent ke wallet, owner wallet), `Transfer`/`TransferChecked` ke akun milik wallet.
   - Jupiter v6: hanya `route` dan `shared_accounts_route` (exact-in). Authority = wallet; akun
     sumber = ATA wallet untuk `input_mint`; akun tujuan = ATA wallet untuk `output_mint`; mint di
     akun instruksi (bila statis) = mint yang dinyatakan; `platform_fee_bps` = 0; `in_amount` di
     data = yang dinyatakan; `quoted_out × (1 − slippage)` ≥ `min_out_amount`.
5. `swap`: tepat satu route Jupiter. `transfer_self`: hanya Compute Budget + System, mint wSOL di
   kedua sisi, tanpa ALT.
6. Jumlah ≤ `max_in_per_tx` dan total hari ini + jumlah ≤ `max_in_per_day`.

"Akun milik wallet" = alamat ATA yang diturunkan dari wallet + mint terdaftar (Token dan
Token-2022), karena kepemilikan akun tidak bisa dibaca offline.

### Address lookup table (ALT) dan risiko sisa

Jupiter sering memakai ALT; isinya tidak bisa dibaca tanpa RPC, dan signer tidak memakai RPC.
Aturan: program yang dipanggil selalu dari kunci statis; **semua akun yang menentukan ke mana
nilai pergi wajib statis** (semua akun instruksi System/Token/ATA, serta authority, sumber, dan
tujuan route Jupiter). Akun yang dimuat dari ALT hanya boleh berupa mint (sudah terikat lewat
alamat ATA) dan akun pool/remaining route Jupiter. Akun kritis dari ALT = tolak.

Risiko sisa yang diterima:

- Isi `route_plan` Jupiter (pool dan langkah swap) tidak didekode; `in_amount`/`quoted_out`/
  slippage dibaca dari ekor data instruksi yang panjangnya tetap. Program Anchor tidak menolak
  byte berlebih, jadi pengirim jahat bisa menaruh argumen asli sebelum ekor palsu. Dampak terburuk
  tetap terbatas pada akun milik wallet: swap dari ATA wallet untuk mint input ke ATA wallet untuk
  mint output, dengan jumlah/slippage yang mungkin lebih buruk dari yang dinyatakan — bukan
  transfer ke pihak lain.
- Akun pool/remaining dari ALT bisa saja akun token lain milik wallet (rute `route` memakai ATA
  wallet untuk mint perantara). Dana tetap di wallet; wallet signer harus wallet khusus berdana
  kecil yang hanya berisi mint terdaftar.
- Siapa pun yang bisa menulis `config.yaml` bisa melonggarkan batas signer; config tidak bisa
  diubah lewat tool agent (aturan #2), dan proses agent berjalan sebagai user yang sama, jadi
  pemisahan ini melindungi dari bug/kompromi logika agent, bukan dari kompromi user OS.

## Log keputusan

`signer_decisions`: waktu, hari UTC, purpose, mint, `in_amount` (unit token, hanya untuk yang
ditandatangani), `in_amount_units`/`min_out_amount` yang dinyatakan, keputusan, alasan, hash
sha256 pesan transaksi. Tidak ada kunci, tanda tangan, atau transaksi.
