# Signer Solana (F7-2, FR-SEC-04, B43)

`taos signer --profile <p>` adalah proses terpisah yang memegang kunci wallet DEX. Proses
agent/OMS tidak pernah memuat kunci; mereka hanya mengirim transaksi yang belum ditandatangani
lewat socket Unix dan menerima transaksi bertanda tangan atau penolakan.

**Status: swap dimatikan.** `signer.allow_swap` default `false`: hanya `transfer_self` (jalur
devnet B45) yang bisa ditandatangani. Swap tetap mati sampai ada keputusan eksplisit untuk menguji
di mainnet.

## Model ancaman: dua mode

| Mode | Melindungi dari | Tidak melindungi dari |
|---|---|---|
| **User OS khusus** (`taos-signer`, disarankan) | bug logika agent/OMS, dan proses agent yang dikompromikan (tidak bisa membaca kunci, tidak bisa ptrace signer) | kompromi root, atau user `taos-signer` itu sendiri |
| **User yang sama** (default bila `allowed_peer_uids` kosong) | bug logika agent/OMS saja | proses agent yang dikompromikan: user yang sama bisa membaca file kunci secara langsung |

Mode user yang sama **lemah** dan hanya untuk pengembangan/paper. Untuk dana nyata, jalankan
signer sebagai user khusus.

### Menyiapkan user khusus (dijalankan operator, bukan oleh TAOS)

```bash
sudo useradd --system --create-home --home-dir /var/lib/taos-signer --shell /usr/sbin/nologin taos-signer
sudo usermod -aG taos-signer <user-agent>          # agent boleh mencapai socket lewat grup
sudo -u taos-signer env TAOS_HOME=/var/lib/taos-signer taos init signer
# config /var/lib/taos-signer/profiles/signer/config.yaml: bagian `signer:` saja, dengan
#   allowed_peer_uids: [<uid user-agent>]
sudo -u taos-signer install -d -m 750 /var/lib/taos-signer/profiles/signer/signer
sudo -u taos-signer solana-keygen new -o /var/lib/taos-signer/profiles/signer/signer/solana.key
sudo chmod 600 /var/lib/taos-signer/profiles/signer/signer/solana.key
```

Unit systemd (`/etc/systemd/system/taos-signer.service`):

```ini
[Unit]
Description=TAOS Solana signer
After=network-online.target

[Service]
User=taos-signer
Group=taos-signer
Environment=TAOS_HOME=/var/lib/taos-signer
ExecStart=/usr/local/bin/taos signer --profile signer
UMask=0077
LimitCORE=0
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/taos-signer
PrivateTmp=true
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Di mode ini folder `signer/` boleh 750 (grup agent masuk ke socket), socket 660, kunci tetap
600 milik `taos-signer`. Agent memakai `SignerClient(<path socket>)` dengan path di atas.

## Berkas di profil

| Path | Isi | Izin |
|---|---|---|
| `signer/` | folder signer, milik user signer | 700 (750 di mode user khusus); akses tulis grup/other ditolak |
| `signer/solana.key` | kunci wallet | 600, file biasa milik user signer; dibuka dengan `O_NOFOLLOW`, diperiksa lewat `fstat` fd yang sama |
| `signer/signer.sock` | socket Unix | 600 (660 di mode user khusus), dibuat di bawah umask 077 |
| `signer/signer.db` | log keputusan (SQLite) | 600 |
| `signer/logs/` | log signer (terpisah dari log agent) | 700/600 |

Format kunci: string base58 dari secret 64 byte, atau array JSON 64 bilangan seperti keluaran
`solana-keygen`. Separuh publik harus cocok dengan secret. Isi file tidak pernah muncul di error,
log, jawaban, atau DB; semua bentuk teksnya didaftarkan ke redaksi log.

Proses signer menyetel `RLIMIT_CORE=0` dan di Linux `PR_SET_DUMPABLE=0` (tanpa core dump, tidak
bisa di-ptrace atau dibaca lewat `/proc/<pid>/mem` oleh proses lain milik user yang sama).

## Peer socket

Sebelum membaca permintaan, signer membaca uid peer (Linux `SO_PEERCRED`, macOS/BSD
`getpeereid`). uid di luar `signer.allowed_peer_uids` (kosong = uid signer sendiri) ditolak.
Bila OS tidak bisa memberi kredensial, koneksi ditolak kecuali `allow_unverified_peer: true`
(hanya untuk dev).

## Config `signer:`

```yaml
signer:
  mints:                      # kosong = tolak semua
    SOL:  {mint: So11111111111111111111111111111111111111112, decimals: 9,
           max_in_per_tx: 0.05, max_in_per_day: 0.2}
    USDC: {mint: EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v, decimals: 6,
           max_in_per_tx: 10, max_in_per_day: 40}
    # token_2022: true hanya untuk mint Token-2022 TANPA transfer hook, transfer fee, atau
    # permanent delegate (signer tidak bisa memeriksa ekstensi mint offline).
  allowed_programs: [...]     # default: Jupiter v6, Compute Budget, ATA, Token, Token-2022, System
  max_compute_unit_price_micro_lamports: 1000000
  max_compute_unit_limit: 1400000
  max_fee_lamports_per_day: 20000000   # fee dasar + prioritas + rent ATA
  allow_swap: false
  max_slippage_bps: 100       # terhadap quote acuan milik signer
  quote_url: https://lite-api.jup.ag/swap/v1/quote
  quote_timeout_s: 5
  allowed_peer_uids: []       # kosong = uid signer sendiri (mode lemah)
  allow_unverified_peer: false
  request_timeout_s: 5        # tenggat TOTAL per koneksi
  max_logged_rejections_per_minute: 60
```

Batas jumlah dalam unit token (`Decimal`), per mint input, per hari UTC, dihitung ulang dari
`signer.db` (bertahan saat restart). Batas ini adalah **plafon kerugian**: seburuk apa pun swap
yang lolos, nilai yang bisa keluar per hari dibatasi `max_in_per_day` per mint ditambah
`max_fee_lamports_per_day`. Transaksi yang ditandatangani dihitung walau tidak jadi dikirim.

## Protokol (JSON per baris, satu permintaan per koneksi, maks 8 KB, tenggat total per koneksi)

- `{"op":"pubkey"}` → `{"pubkey":"<base58>"}`
- `{"op":"sign","tx":"<base64 VersionedTransaction>","context":{"purpose":"swap"|"transfer_self",
  "input_mint":..,"output_mint":..,"in_amount":"<u64>","min_out_amount":"<u64>"}}`
  → `{"signed_tx":"<base64>"}` atau `{"rejected":"<alasan>"}`

Klien: `taos.signer.client.SignerClient` (`for_profile(paths)` untuk mode user yang sama,
`SignerClient(path)` untuk mode user khusus; `pubkey()`, `sign(tx_b64, SignContext) -> str`;
melempar `SignerRejectedError` / `SignerUnavailableError`).

Pemakai: venue Solana live (`venues/solana_dex.py`) dan `taos signer-selftest --profile <p>`
(transfer_self devnet, B45). Langkah operator: `docs/runbook-solana-live.md`.

## Kebijakan

Semua dicek pada instruksi tingkat atas; yang tidak dikenali ditolak.

1. Transaksi base64 valid, ≤ 1232 byte, pesan legacy atau v0, kunci statis tanpa duplikat.
2. Fee payer = wallet signer, satu-satunya penanda tangan, dan writable.
3. Mint input/output terdaftar. `swap` hanya bila `allow_swap: true`.
4. Program di `allowed_programs` **dan** punya aturan di signer:
   - Compute Budget: hanya `SetComputeUnitLimit` (≤ batas) dan `SetComputeUnitPrice` (≤ batas),
     masing-masing paling banyak sekali.
   - System: hanya `Transfer` dari wallet; `swap` → ke ATA wSOL wallet di program Token (wrap,
     hanya bila input = wSOL, total ≤ `in_amount`); `transfer_self` → ke wallet, total =
     `in_amount`.
   - Associated Token: hanya `Create`/`CreateIdempotent`, payer = owner = wallet, akun = ATA
     wallet untuk mint terdaftar di program token yang sesuai.
   - Token/Token-2022: hanya `SyncNative`, `CloseAccount` (rent ke wallet, owner wallet),
     `Transfer`/`TransferChecked` (sumber DAN tujuan = ATA wallet untuk mint terdaftar yang sama;
     mint `TransferChecked` = mint akun). Token-2022 hanya untuk mint bertanda `token_2022`.
   - Jupiter v6: hanya `route` dan `shared_accounts_route` (exact-in), didekode **penuh** sesuai
     IDL; byte sisa ditolak. Langkah `route_plan` hanya varian AMM yang dipin (Whirlpool,
     Raydium CLMM, Meteora DLMM — tata letaknya dicocokkan dengan transaksi Jupiter nyata di
     `tests/fixtures/jupiter_swaps.json`); indeks token maju dan dalam rentang, persen per input
     berjumlah 100. Authority = wallet; sumber = ATA wallet untuk `input_mint`; tujuan = ATA
     wallet untuk `output_mint`; mint (bila statis) = yang dinyatakan; `platform_fee_bps` = 0 dan
     akun platform fee = sentinel kosong (alamat program Jupiter). `in_amount` = yang dinyatakan;
     `min_out` route (dibulatkan ke atas seperti `otherAmountThreshold`) ≥ `min_out_amount`.
   - Akun lain di instruksi Jupiter (pool/remaining, statis) tidak boleh berupa ATA wallet (Token
     atau Token-2022) untuk mint apa pun selain input/output, dari mint terdaftar maupun mint yang
     terlihat di kunci statis. Wallet sendiri boleh muncul: AMM seperti Whirlpool memakainya
     sebagai authority leg (terlihat di fixture nyata).
5. `swap`: tepat satu route Jupiter, lalu signer meminta **quote acuan sendiri** ke `quote_url`
   untuk mint dan `in_amount` yang sama; `min_out` route wajib ≥ quote × (1 − `max_slippage_bps`
   / 10000). Quote gagal/tidak terbaca = tolak.
6. `transfer_self`: hanya Compute Budget + System, mint wSOL di kedua sisi, tanpa ALT.
7. Jumlah ≤ `max_in_per_tx`, total hari ini + jumlah ≤ `max_in_per_day`, dan fee hari ini + fee
   transaksi ini ≤ `max_fee_lamports_per_day`. Fee = 5000 lamport per tanda tangan + harga CU ×
   batas CU (tanpa `SetComputeUnitLimit` dianggap 1.400.000) + 2.039.280 lamport per pembuatan ATA.

### Address lookup table (ALT)

Isi ALT tidak bisa dibaca tanpa RPC, dan signer tidak memakai RPC. Program yang dipanggil selalu
dari kunci statis; semua akun yang menentukan ke mana nilai pergi wajib statis (semua akun
System/Token/ATA, serta authority, sumber, tujuan, dan akun platform fee route Jupiter). Akun dari
ALT hanya boleh berupa mint (sudah terikat lewat alamat ATA) dan akun pool/remaining route. Akun
kritis dari ALT = tolak.

### Risiko sisa (jujur)

Sebelum review #133, dokumen ini menyebut dampak terburuk "tetap di dalam wallet". Itu salah:
ekor data Jupiter bisa dipalsukan dan akun pool tidak diperiksa. Setelah perbaikan, yang tersisa:

- **Akun pool dari ALT tidak terlihat.** Wallet sebagai authority bisa saja mendebit akun token
  lain milik wallet yang dimuat lewat ALT, atau akun bukan-ATA milik wallet. Karena itu **wallet
  signer wajib wallet khusus yang hanya berisi mint terdaftar**, dengan saldo kecil.
- **Kualitas eksekusi.** Program AMM yang dipin memutuskan sendiri jalur di dalam pool; signer
  hanya menjamin `min_out` ≥ quote acuannya sendiri dikurangi `max_slippage_bps`. Quote acuan
  berasal dari API Jupiter publik: bila API itu dikompromikan bersamaan dengan agent, perlindungan
  harga hilang dan yang tersisa hanya plafon kerugian harian.
- **Mint Token-2022** yang ditandai `token_2022: true` dianggap tanpa ekstensi berbahaya; signer
  tidak bisa memverifikasinya offline.
- **Mode user yang sama** tidak melindungi dari agent yang dikompromikan (lihat tabel di atas).
- Siapa pun yang bisa menulis config signer bisa melonggarkan kebijakan. Di mode user khusus
  config berada di home `taos-signer`, bukan di profil agent.

## Log keputusan

`signer_decisions`: waktu, hari UTC, purpose, mint, `in_amount` (unit token, hanya yang
ditandatangani), `in_amount_units`/`min_out_amount` yang dinyatakan, keputusan, alasan, hash
sha256 pesan transaksi, `fee_lamports` (yang ditandatangani). Penolakan di atas
`max_logged_rejections_per_minute` hanya menaikkan penghitung `signer_suppressed_rejections`.
Nilai rusak (negatif, NaN, tak terbaca) di log membuat penandatanganan ditolak (fail-closed).
Tidak ada kunci, tanda tangan, atau transaksi.
