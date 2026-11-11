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
  quote_timeout_s: 5          # tenggat TOTAL, jawaban maks 128 KB
  rpc_url: https://api.devnet.solana.com   # RPC milik signer untuk membaca ALT (https saja);
                              # swap mainnet WAJIB disetel ke RPC mainnet, kalau tidak swap ditolak
  rpc_timeout_s: 5            # tenggat TOTAL baca semua ALT satu permintaan, jawaban maks 64 KB
  allow_private_endpoints: false  # true hanya untuk node RPC milik sendiri di localhost/jaringan
                              # privat; URL dengan kredensial (user:pass@) selalu ditolak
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
     IDL; byte sisa ditolak; route_plan maks 16 langkah. Langkah `route_plan` hanya varian AMM
     yang dipin (Whirlpool, Raydium CLMM, Meteora DLMM); indeks token maju dan dalam rentang,
     persen per input berjumlah 100. Authority = wallet; sumber = ATA wallet untuk `input_mint`;
     tujuan = ATA wallet untuk `output_mint`; mint (sudah di-resolve, boleh dari ALT) = yang
     dinyatakan; `platform_fee_bps` = 0 dan akun platform fee = sentinel kosong (alamat program
     Jupiter). `in_amount` = yang dinyatakan; `min_out` route (dibulatkan ke atas seperti
     `otherAmountThreshold`) ≥ `min_out_amount`. Aturan akun lengkap: "Akun route Jupiter" di
     bawah.
5. `swap`: tepat satu route Jupiter. **Sebelum** lock global diambil, signer membaca ALT (lihat
   bawah) dan meminta **quote acuan sendiri** ke `quote_url` untuk mint dan `in_amount` yang sama
   (tenggat total, ukuran jawaban dibatasi); `min_out` route wajib ≥ quote × (1 −
   `max_slippage_bps` / 10000). Quote/ALT gagal atau tidak terbaca = tolak.
6. `transfer_self`: hanya Compute Budget + System, mint wSOL di kedua sisi, tanpa ALT.
7. Jumlah ≤ `max_in_per_tx`, total hari ini + jumlah ≤ `max_in_per_day`, dan fee hari ini + fee
   transaksi ini ≤ `max_fee_lamports_per_day`. Fee = 5000 lamport per tanda tangan + harga CU ×
   batas CU (tanpa `SetComputeUnitLimit` dianggap 1.400.000) + 2.039.280 lamport per pembuatan ATA.

### Address lookup table (ALT) — dibaca signer sendiri

Sejak review ulang #133 (MEDIUM-1) signer **membaca setiap ALT** yang dirujuk transaksi v0 `swap`
lewat RPC miliknya sendiri (`signer.rpc_url`, https; default RPC publik devnet), dengan
`getAccountInfo` (base64, commitment `finalized`), tenggat total `rpc_timeout_s`, jawaban maks
64 KB, dan maks 8 tabel per transaksi. RPC ini tidak pernah datang dari klien/agent dan signer
tidak mengimpor `taos.venues` (JSON-RPC minimal di `signer/alt.py`).

Setiap tabel wajib: dimiliki program `AddressLookupTab1e1111111111111111111111111`; tipe akun =
tabel; header 56 byte utuh (tipe u32, slot deaktivasi u64, slot extend u64, indeks awal u8,
Option<authority>, padding) diikuti alamat 32 byte (maks 256); **slot deaktivasi = u64::MAX**
(tabel yang sedang/selesai dideaktivasi ditolak); setiap indeks writable/readonly yang dirujuk
ada di isi tabel saat dibaca (indeks di luar = tolak, sehingga "extend setelah tanda tangan" tidak
bisa memasukkan alamat baru). Akun dimuat dengan urutan runtime v0: kunci statis, lalu writable
semua tabel, lalu readonly semua tabel; duplikat terhadap kunci statis ditolak. RPC gagal, tabel
tidak ada, isi rusak, atau tenggat lewat = tolak. Isi ALT hanya bisa ditambah selama tabel aktif
dan alamat tabel yang ditutup tidak bisa dibuat ulang, jadi indeks yang sudah dibaca tetap
menunjuk alamat yang sama sampai blockhash transaksi kedaluwarsa.

Setelah itu **semua** pemeriksaan tujuan/kepemilikan/akun asing dijalankan atas daftar akun yang
sudah di-resolve penuh. Akun yang menentukan ke mana nilai pergi tetap wajib statis (semua akun
System/Token, payer/ATA/owner instruksi ATA, serta authority, sumber, tujuan, dan akun platform
fee route Jupiter); program token di instruksi ATA boleh dari ALT (nilainya sudah diketahui).
`transfer_self` tetap tanpa ALT. Swap yang dimatikan (`allow_swap: false`) tidak memicu panggilan
RPC/quote sama sekali.

### Akun route Jupiter (atas daftar akun ter-resolve)

1. **Akun tetap.** `route`: authority (1) = wallet, sumber (2) = ATA input, tujuan user (3) = ATA
   output, tujuan (4) = sentinel Jupiter atau ATA output, mint tujuan (5) = `output_mint`,
   platform fee (6) = sentinel. `shared_accounts_route`: authority user (2) = wallet, sumber (3),
   tujuan (6), mint (7, 8), platform fee (9) seperti di atas, **dan** program authority (1) = PDA
   `["authority", [id]]` program Jupiter untuk `id` di data instruksi, akun program sumber (4) /
   tujuan (5) = ATA PDA itu untuk mint input/output di program token mint tersebut (LOW-1;
   dicocokkan dengan semua fixture shared nyata, seed dari `find_jupiter_program_authority` di
   jup-ag/jupiter-cpi).
2. **Tidak ada ATA wallet asing.** Tidak satu pun akun instruksi (statis maupun dari ALT) boleh
   ATA wallet (Token/Token-2022) untuk mint selain input/output; kandidat mint = mint terdaftar +
   semua kunci statis + semua kunci dari ALT.
3. **Leg per langkah.** Remaining accounts (mulai indeks 9 untuk `route`, 13 untuk shared)
   dipotong per langkah `route_plan` sesuai tata letak IDL jupiter-cpi, dan harus habis tepat:

   | Varian (tag) | Program resmi (dipin) | Akun leg (IDL) | Authority leg | Sumber → tujuan | Program token | Mint |
   |---|---|---|---|---|---|---|
   | Whirlpool (17) | `whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc` | 12 tetap | 2 (`tokenAuthority`) | `a_to_b`=1: 4 → 6; `a_to_b`=0: 6 → 4 (`tokenOwnerAccountA/B`) | 1 | — |
   | RaydiumClmm (26) | `CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK` | 11 + tick array tambahan, diakhiri alamat program Jupiter | 1 (`payer`) | 4 → 5 (`input/outputTokenAccount`) | 9 | — |
   | MeteoraDlmm (38) | `LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo` | 16 + bin array tambahan, diakhiri alamat program Jupiter | 11 (`user`) | 5 → 6 (`userTokenIn/Out`) | 12, 13 | 7, 8 (`tokenX/YMint`) |

   Offset dihitung dari akun program AMM (offset 0) dan diverifikasi pada 7 transaksi Jupiter
   nyata (1, 2, dan 3 langkah; split route DLMM+Whirlpool) di `tests/fixtures/jupiter_swaps.json`
   dengan ALT rekaman di `tests/fixtures/jupiter_alts.json`. Akun pertama tiap leg wajib
   **program AMM resmi varian itu**; leg yang terpotong, leg variabel tanpa terminator, atau akun
   sisa di luar leg = tolak.
4. **Wallet hanya di posisi authority.** `route`: wallet hanya di indeks 1 dan di authority tiap
   leg, dan authority leg wajib wallet. Shared: wallet hanya di indeks 2; authority setiap leg
   wajib PDA program Jupiter (bukan wallet).
5. **Arah dan aliran token tiap leg** (review ulang M1). Sumber/tujuan leg (tabel di atas; arah
   Whirlpool dari flag `a_to_b` di data langkah) dipetakan ke indeks token `route_plan`: indeks 0
   = akun input (ATA wallet untuk `input_mint` di `route`, ATA PDA posisi 4 di shared), indeks
   terakhir = akun output (ATA wallet untuk `output_mint` / ATA PDA posisi 5). Satu indeks = satu
   akun dan satu akun = satu indeks, jadi leg terbalik, ATA yang sama di kedua sisi, atau perantara
   yang tidak menyambung (keluaran leg n ≠ masukan leg n+1) ditolak. `route` biasa tidak boleh
   punya token perantara sama sekali (menutup ATA wallet untuk mint yang tidak muncul di transaksi);
   Jupiter memakai shared route untuk multi-hop. Diverifikasi pada ketujuh fixture nyata, termasuk
   multi-hop shared yang leg perantaranya memakai akun milik PDA.
6. **Program token dan mint leg** (L3). Posisi program token tiap leg wajib Token atau
   Token-2022; mint pool DLMM (`tokenX/YMint`) wajib memuat `input_mint` bila langkah itu
   memakai token input (indeks 0) dan `output_mint` bila memakai token output (indeks terakhir).
   Whirlpool dan Raydium CLMM tidak menaruh mint di akun leg-nya (IDL), jadi untuk keduanya mint
   terikat lewat akun token sumber/tujuan.
7. **Pra-cek sebelum jaringan** (L5). Sebelum ALT/quote diambil: fee payer dan penanda tangan
   sah, tepat satu instruksi Jupiter dengan program statis, dan data route-nya terdekode penuh.
   Paling banyak 2 permintaan boleh sedang berjaringan bersamaan; sisanya ditolak "signer busy".

**Kesetaraan pemotongan leg (review ulang M2): diuji dengan simulasi mainnet, 2026-11-11.** Signer
memotong leg variabel (Raydium CLMM, Meteora DLMM) pada **alamat program Jupiter pertama setelah
jumlah akun tetap IDL**. Program Jupiter tertutup, jadi ini diuji perilaku (black-box) terhadap
program on-chain yang sebenarnya:

- **Cara.** 7 transaksi Jupiter segar (lite-api `quote` + `swap`, dibatasi `dexes=`) dibangun
  untuk **alamat publik** hot wallet bursa `9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM` (sudah
  memegang SOL/USDC; tanpa kunci, tidak pernah ditandatangani atau dikirim), lalu
  `simulateTransaction` di RPC mainnet publik (`sigVerify: false`, `replaceRecentBlockhash: true`,
  `innerInstructions: true`). Cakupan: Whirlpool, Raydium CLMM, Meteora DLMM tunggal; split 3-leg
  (DLMM+DLMM+Whirlpool, DLMM+DLMM+CLMM); `shared_accounts_route` multi-hop (CLMM×2, CLMM×3,
  DLMM→Whirlpool). Dari tiap transaksi dirakit hingga 13 varian yang **hanya** mengubah daftar
  indeks akun instruksi Jupiter (70 simulasi): terminator dini, alamat Jupiter di slot akun tetap
  (writable dan read-only), akun/terminator tambahan setelah leg Whirlpool, leg bergeser satu,
  terminator ganda/hilang, batas leg maju/mundur, tick/bin array dipindah ke leg berikutnya,
  dibuang, atau digandakan. Rekaman: `tests/fixtures/jupiter_leg_split.json`; uji offline
  `tests/unit/signer/test_jupiter_leg_split.py`; uji ulang berjaringan
  `tests/network/test_jupiter_leg_split_sim.py` (`-m network`), perekam
  `python -m tests.network.record_leg_split`, varian di `tests/unit/signer/leg_split.py`.
- **Terverifikasi.** (1) Ketujuh transaksi asli sukses dan daftar akun CPI ke tiap program AMM
  (inner instructions) **sama persis** dengan leg signer (tanpa akun program dan terminator).
  (2) Satu model pemotongan menjelaskan **semua** 77 simulasi: leg tetap = jumlah akun IDL (akun
  setelah 12 akun Whirlpool tidak ikut ke CPI); leg variabel berakhir di alamat Jupiter pertama
  *setelah* akun tetap (CPI terminator dini menerima tepat akun tetap); alamat Jupiter **di dalam**
  akun tetap bukan terminator (AMM menerima leg utuh dan menolak slot itu sendiri:
  `amm_config`, `bin_array_bitmap_extension`, `oracle`); tanpa terminator leg berlanjut ke akhir
  daftar. Ini aturan yang sama dengan signer. (3) Setiap varian yang **diterima** signer (alamat
  Jupiter di slot tetap, array dipindah/dibuang/digandakan) menjalankan CPI dengan akun yang sama
  dengan leg signer, atau gagal atomik (CPI writable ditolak runtime, AMM menolak akun, atau adapter
  DLMM Jupiter panic `meteora_dlmm.rs:40:30` sebelum CPI). **Tidak ada** varian yang diterima signer
  tetapi dipotong berbeda on-chain. (4) Semua varian yang menggeser batas leg ditolak signer;
  on-chain mereka gagal (`IncorrectSwapProgramId` 6027, `AccountNotEnoughKeys`, panic) atau, untuk
  akun berlebih setelah leg terakhir, sukses dengan akun yang sama (signer lebih ketat).
  (5) Tag 17/26/38 = `Whirlpool`/`RaydiumClmm`/`MeteoraDlmm` di IDL Anchor yang dipublikasikan
  program Jupiter on-chain (akun `anchor:idl`), dan akun bukan-program di posisi program leg
  ditolak Jupiter dengan `IncorrectSwapProgramId`.
- **Tidak terverifikasi.** Perilaku di luar sampel ini (program Jupiter bisa di-upgrade kapan
  saja; uji ulang sebelum mengaktifkan swap dan setelah upgrade); varian `Swap` lain (mis. tag 47
  `WhirlpoolSwapV2`, tetap ditolak signer); apakah Jupiter mencocokkan program AMM **spesifik per
  varian** (yang diuji hanya akun bukan-program di posisi itu; signer tetap memaksa pin sendiri);
  apa yang dicek adapter DLMM di `meteora_dlmm.rs:40` (hanya terlihat sebagai panic); devnet tidak
  diuji (pool yang sama tidak tersedia).

**Pin program AMM: apa yang terverifikasi.** Ketiga program id cocok dengan sumber resmi
(`declare_id!` di orca-so/whirlpools `programs/whirlpool/src/lib.rs` dan raydium-io/raydium-clmm
`programs/amm/src/lib.rs`; `ts-client/src/dlmm/constants/index.ts` dan `idls/dlmm.json` di
MeteoraAg/dlmm-sdk), ketiganya akun executable milik BPFLoaderUpgradeable di mainnet, dan sama dengan akun program leg di semua
fixture nyata. Bahwa program Jupiter v6 **sendiri** memaksa program id per varian on-chain **tidak
bisa diverifikasi dari sumber publik**: jupiter-cpi hanya berisi IDL dan helper (program Jupiter
v6 tidak open source). Karena itu signer memaksakan pin itu sendiri (langkah 3).

### Risiko sisa (jujur)

Sebelum review #133, dokumen ini menyebut dampak terburuk "tetap di dalam wallet". Itu salah:
ekor data Jupiter bisa dipalsukan dan akun pool tidak diperiksa. Setelah perbaikan #133 dan
review ulangnya (ALT dibaca, posisi wallet dan program AMM dipin), yang tersisa:

- **RPC milik signer dipercaya** untuk isi ALT. RPC yang dikompromikan (atau MITM terhadap
  https) bisa menyajikan isi tabel palsu sehingga pemeriksaan berjalan atas alamat yang salah.
  Gunakan RPC yang dipercaya operator; config signer tidak bisa diubah agent di mode user khusus.
  Default devnet tidak punya ALT mainnet, jadi swap mainnet tanpa `rpc_url` mainnet ditolak.
- **Akun token non-ATA milik wallet** (akun token keypair biasa) tidak bisa dikenali tanpa membaca
  datanya. Di route biasa posisi yang bisa didebit AMM dipin ke ATA input/output, tetapi wallet
  signer tetap **wajib wallet khusus yang hanya berisi mint terdaftar**, dengan saldo kecil.
- **Pemotongan leg** mengikuti tata letak IDL dan cocok dengan program Jupiter on-chain pada
  simulasi 2026-11-11 (lihat M2 di atas), tetapi program Jupiter bisa di-upgrade. Bila tata
  letaknya berubah, transaksi Jupiter asli akan ditolak (fail-closed); perubahan cara Jupiter
  memotong yang tetap memakai tata letak sama hanya tertangkap dengan menjalankan ulang uji
  `-m network`. Varian/versi baru harus dipin ulang dari fixture baru.
- **Kualitas eksekusi.** Program AMM yang dipin memutuskan sendiri jalur di dalam pool; signer
  hanya menjamin `min_out` ≥ quote acuannya sendiri dikurangi `max_slippage_bps`. Quote acuan
  berasal dari API Jupiter publik: bila API itu dikompromikan bersamaan dengan agent, perlindungan
  harga hilang dan yang tersisa hanya plafon kerugian harian.
- **Tenggat HTTP** diperiksa di antara potongan jawaban; satu potongan yang macet dibatasi timeout
  baca httpx, jadi satu permintaan keluar paling lama < 2 × tenggatnya. Kerja jaringan terjadi di
  luar lock, sehingga tidak menahan permintaan lain.
- **Latensi terburuk satu `sign` swap** (L7) ≈ `request_timeout_s` (baca permintaan) + < 2 ×
  `rpc_timeout_s` (semua ALT) + < 2 × `quote_timeout_s` + tunggu lock (evaluasi permintaan lain,
  milidetik); dengan default ≈ 25 detik. `SignerClient` default memakai timeout socket 5 detik:
  klien yang menyerah **tidak membatalkan** permintaan. Signer tetap bisa menandatangani dan
  mencatat baris `signed` (yang dihitung ke batas harian) walau jawabannya tidak pernah diterima.
  Pemanggil sebaiknya memberi `timeout_s` ≥ latensi terburuk dan memperlakukan timeout sebagai
  "status tidak diketahui" (cek log keputusan / chain), bukan sebagai penolakan.
- **Klien HTTP signer** memakai `trust_env=False` (variabel proxy/CA/netrc proses diabaikan);
  URL dengan kredensial ditolak; host lokal/privat hanya dengan `allow_private_endpoints: true`.
  Operator tetap wajib memasok RPC yang dipercaya: rahasia API key di path/query URL tersimpan di
  config signer dan tidak pernah dikirim ke agent.
- **Mint Token-2022** yang ditandai `token_2022: true` dianggap tanpa ekstensi berbahaya; signer
  tidak bisa memverifikasinya offline.
- **Mode user yang sama** tidak melindungi dari agent yang dikompromikan (lihat tabel di atas).
- Siapa pun yang bisa menulis config signer bisa melonggarkan kebijakan (termasuk `rpc_url`). Di
  mode user khusus config berada di home `taos-signer`, bukan di profil agent.
- `allow_swap` tetap default `false`; perubahan ini membuat swap *bisa* diaktifkan dengan aman
  untuk uji mainnet kecil, bukan mengaktifkannya.

### Daftar wajib sebelum `allow_swap: true`

1. Wallet signer khusus, hanya berisi mint terdaftar, saldo kecil; mode user OS khusus.
2. `rpc_url` = RPC mainnet yang dipercaya operator (bukan dari agent); `quote_url` default.
3. **Uji kesetaraan pemotongan leg (M2)**: dilakukan 2026-11-11 (lulus, lihat di atas). Jalankan
   ulang tepat sebelum mengaktifkan swap dan setelah setiap upgrade program Jupiter:
   `uv run pytest -m network tests/network/test_jupiter_leg_split_sim.py` (baca-saja: quote/swap
   lite-api + `getAccountInfo`/`simulateTransaction` RPC publik, tanpa kunci, tanpa dana, tanpa
   kirim). Gagal = jangan aktifkan swap.
4. Ambil ulang fixture (`tests/fixtures/jupiter_swaps.json` + `jupiter_alts.json`) dan jalankan
   test signer; varian/tata letak baru = pin ulang dulu.
5. `SignerClient(timeout_s=...)` di venue ≥ latensi terburuk di atas.

## Log keputusan

`signer_decisions`: waktu, hari UTC, purpose, mint, `in_amount` (unit token, hanya yang
ditandatangani), `in_amount_units`/`min_out_amount` yang dinyatakan, keputusan, alasan, hash
sha256 pesan transaksi, `fee_lamports` (yang ditandatangani). Penolakan di atas
`max_logged_rejections_per_minute` hanya menaikkan penghitung `signer_suppressed_rejections`.
Nilai rusak (negatif, NaN, tak terbaca) di log membuat penandatanganan ditolak (fail-closed).
Tidak ada kunci, tanda tangan, atau transaksi.
