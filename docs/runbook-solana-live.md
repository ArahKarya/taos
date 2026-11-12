# Runbook: venue Solana live, devnet, dan signer (F7-3, #130)

**Status penting: swap live di mainnet DIMATIKAN** (B45, di luar cakupan F7). Yang bisa diuji
sekarang tanpa dana sungguhan:

- paper DEX dengan quote Jupiter nyata (`jup-paper`, F7-1);
- jalur signer -> kirim -> konfirmasi di **devnet** lewat transfer SOL ke diri sendiri.

Tidak ada langkah di runbook ini yang meminta deposit dana. SOL devnet gratis dari faucet devnet
dan tidak bernilai.

## 1. Profil `jup-live-devnet`

```bash
taos init jup-live-devnet
```

`~/.taos/profiles/jup-live-devnet/config.yaml`:

```yaml
mode: live_micro
base_currency: USDC
equity_allocation: 20
venues:
  jup:
    type: solana            # venue DEX live (F7-3)
    chain: solana
    cluster: devnet         # default; mainnet harus ditulis eksplisit (cluster: mainnet)
    # rpc_url: https://api.devnet.solana.com   # default cluster; SATU endpoint konsisten
    live_swaps_acknowledged: false             # biarkan false (B45)
    priority_fee_lamports: 50000               # batas atas fee prioritas per swap
    confirm_timeout_s: 45
    tokens:
      SOL:  {mint: So11111111111111111111111111111111111111112, decimals: 9, reference: SOL/USDT}
      USDC: {mint: EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v, decimals: 6}
risk:
  max_price_age_s: 15
  stop_attach_timeout_s: 15
  allowlist:
    jup: [SOL/USDC]
signer:
  allow_swap: false         # biarkan false (B45)
  mints:
    SOL:  {mint: So11111111111111111111111111111111111111112, decimals: 9,
           max_in_per_tx: 0.001, max_in_per_day: 0.01}
```

- `taos run --profile jup-live-devnet` memeriksa saat start: genesis hash RPC = cluster di config
  (URL yang salah cluster ditolak), `taos signer` menjawab pubkey (kalau tidak: start ditolak).
- Harga tetap dari Jupiter publik (Jupiter hanya ada di mainnet); saldo wallet dibaca dari devnet.
  Karena swap mati, setiap order ditolak dengan alasan `live swaps are disabled`. Profil ini
  berguna untuk membuktikan perakitan, rekonsiliasi saldo, dan jalur signer, bukan untuk trading.

## 2. Menjalankan `taos signer`

Ikuti `docs/signer-solana.md`:

- mode **user OS khusus** (`taos-signer`, unit systemd) adalah yang disarankan; langkah
  `useradd`, izin folder, `solana-keygen new`, dan unit systemd ada di bagian "Menyiapkan user
  khusus";
- mode user yang sama hanya untuk pengembangan: kunci di
  `~/.taos/profiles/jup-live-devnet/signer/solana.key` (izin 600), lalu
  `taos signer --profile jup-live-devnet`.

Gunakan **wallet khusus devnet** yang baru dibuat, bukan wallet yang pernah memegang aset.

## 3. Selftest devnet (B45)

```bash
taos signer-selftest --profile jup-live-devnet            # default 1000 lamport
taos signer-selftest --profile jup-live-devnet --lamports 5000
```

Urutan: pubkey dari signer -> genesis hash RPC harus devnet/testnet (mainnet ditolak sebelum
transaksi dibangun) -> transaksi `transfer_self` (satu System Transfer wallet -> wallet, tanpa
ALT) -> `taos signer` menandatangani dengan konteks `transfer_self` -> kirim sekali -> konfirmasi.
Keluaran: cluster, wallet, `outcome: confirmed <signature>` (exit 0) atau alasan (exit 1).

- `insufficient_funds`: wallet devnet belum punya SOL devnet. Ambil dari faucet devnet resmi
  (gratis, tanpa deposit), mis. `solana airdrop 1 <wallet> --url devnet`.
- `signer_rejected`: periksa `signer.mints.SOL` (max_in_per_tx/max_in_per_day dalam SOL).
- Test otomatis yang menyentuh devnet sungguhan: `TAOS_DEVNET_PROFILE=jup-live-devnet uv run
  pytest -m network tests/network` (dilewati di CI).

## 4. Swap live (belum diaktifkan)

Venue menolak setiap swap kecuali **keduanya** `signer.allow_swap: true` dan
`venues.<v>.live_swaps_acknowledged: true`. `live_swaps_acknowledged` hanya diterima dengan
`cluster: mainnet` (Jupiter hanya membangun transaksi mainnet; di devnet swap pasti gagal).
Mengaktifkannya di mainnet butuh keputusan eksplisit (B45); jangan lakukan sebagai bagian dari F7.
Signer membaca ALT swap lewat RPC miliknya sendiri: untuk swap mainnet `signer.rpc_url` juga harus
RPC mainnet (lihat `docs/signer-solana.md`), kalau tidak setiap swap ditolak signer.
Bila suatu saat aktif, yang dijamin kode:

- quote ExactIn dengan AMM yang dipin signer, tanpa platform fee; transaksi dari
  `POST /swap/v1/swap` (wrap/unwrap SOL, CU dinamis, fee prioritas <= `priority_fee_lamports`);
- signature + blockhash + lastValidBlockHeight dicatat di `solana_swaps` sebelum dikirim; status
  tidak pasti = order tetap SUBMITTED dan **tidak ada swap baru** sampai CONFIRMED/FAILED/EXPIRED;
- fill dari perubahan saldo transaksi, bukan quote; fee (jaringan + sewa ATA) dicatat dalam SOL
  untuk pasangan base SOL, dan dikonversi ke token quote untuk base lain;
- jual SOL tidak pernah menghabiskan `sol_fee_reserve` (default 0.01 SOL) di wallet;
- swap yang gagal/kedaluwarsa membuat simbol itu menunggu 2, 4, 8 ... maks 30 detik;
- konfirmasi di commitment `confirmed`; setiap sinkron fill memeriksa ulang paling banyak 5 fill
  (terlama dulu) di `finalized` dan berhenti pada error RPC transient pertama. Fill yang tidak ada
  di finalized >= 150 slot setelah slot-nya pada DUA sinkron terpisah (fork), mendarat dengan
  error, atau di slot lain ditandai `finality = suspect` dan operator mendapat peringatan Telegram
  (penanda di tabel: gagal kirim diulang, tidak hilang saat restart). Suspect dicek ulang beberapa
  kali dan kembali `finalized` bila transaksinya muncul. Fill dari `taos dex resolve` (slot tidak
  diketahui) dan fill lebih tua dari 1 jam tidak pernah dinilai "hilang" (RPC bisa memangkas
  riwayat): setelah 5 kali tidak ditemukan menjadi `unverified` tanpa peringatan. Fill yang sudah
  ada sebelum migrasi 0009 ditandai `legacy` (tidak dicek). Posisi journal **tidak** diubah
  otomatis (periksa wallet + rekonsiliasi, lalu `taos baseline` bila saldo memang berbeda);
- swap yang mendarat FAILED tetap membayar fee jaringan (B56): `meta.fee` dibaca di commitment
  `finalized`, dinilai ke token quote dari harga ter-cache (sama dengan sumber fee fill), lalu
  OMS membukukannya **sekali** ke PnL terealisasi simbol itu (masuk ekuitas, R15/R16, laporan).
  Selama fee belum bernilai (belum final, meta tak terbaca, harga SOL belum ter-cache, atau fee
  di luar 0..0,05 SOL), fee **tertunda**: order pembuka venue itu ditolak R5 ("unbooked
  transaction fee pending"), sedangkan exit, stop, snapshot PnL, dan kill switch R15/R16 tetap
  jalan. Fee dicoba lagi tiap sinkron (paling lambat ~60 s lewat rekonsiliasi bila tidak ada
  posisi/order). Fee yang tertunda > 10 menit memicu satu peringatan Telegram per signature (lihat
  4a). `taos status` menampilkan fee yang belum dibukukan; `taos dex resolve --as failed` untuk
  transaksi yang mendarat dengan error mencatat lamport-nya (dibukukan oleh `taos run` berikutnya);
- penolakan kirim `insufficient_funds` (wallet kurang SOL untuk fee/sewa, atau kurang token
  input; termasuk wallet yang belum pernah didanai, #142): panggilan itu tidak menyiarkan, order
  tetap SUBMITTED sampai blockhash kedaluwarsa (~1-2 menit) lalu EXPIRED, tanpa swap kedua;
  operator mendapat peringatan untuk mengisi wallet.

## 4a. Swap macet (`taos dex`)

Selama satu swap belum pasti, **semua** swap baru ditolak (tidak pernah ada swap ganda). Bila
statusnya tak kunjung pasti (lebih dari `stuck_swap_alert_min`, default 10 menit) atau transaksi
mendarat tetapi saldonya tak terbaca, operator mendapat peringatan Telegram (outbox), lalu:

```bash
taos dex swaps --profile <p>                         # daftar swap terbaru + status
# hentikan `taos run` profil itu dulu (resolve memegang lock profil)
taos dex resolve <client_order_id> --profile <p> --as failed --yes
taos dex resolve <client_order_id> --profile <p> --as confirmed --signature <sig> \
    --filled-qty <qty BASE> --price <QUOTE per BASE> --yes
```

`resolve` selalu memeriksa ulang status signature on-chain sebelum menulis: `failed` hanya bila
signature tidak ada on-chain DAN blockhash-nya sudah tidak berlaku (atau mendarat dengan error);
`confirmed` hanya bila mendarat tanpa error, dengan qty/harga dari penjelajah blok. Alasan dan hasil
cek dicatat di baris `solana_swaps`.

Fee swap FAILED yang tertunda dan **tidak akan pernah** terbaca (RPC sudah memangkas riwayat,
transaksi dibuang fork sehingga fee sebenarnya tidak terbayar, atau RPC terus memberi angka tidak
masuk akal): periksa transaksi di penjelajah blok, lalu bebaskan fee itu (dibukukan 0, sekali,
dengan jejak audit di tabel `tx_fee_waivers`). Hanya CLI operator, bukan tool agent:

```bash
# hentikan `taos run` profil itu dulu (waive-fee memegang lock profil)
taos dex waive-fee <signature> --profile <p> --reason "riwayat RPC terpangkas; fee 0.000025 SOL di explorer"
```

`waive-fee` menolak bila fee itu tidak tertunda atau baris swap-nya dari sebelum migrasi 0011;
menjalankannya dua kali tidak mengubah apa pun ("already waived"). Tidak ada batas waktu yang
otomatis menganggap fee nol.

## 4b. URL RPC berkunci

URL penyedia RPC yang memuat kunci (path, query, atau user info) **tidak** ditulis di
`config.yaml` (validasi menolak query/user info). Taruh di `.env` profil (izin 600):

```
SOLANA_RPC_URL=https://<penyedia>/<kunci>
```

dan set `rpc_url_env: SOLANA_RPC_URL` di venue. Nilainya didaftarkan ke redaksi log; pesan error
hanya menyebut skema + host.

## 5. Kill, panic, dan stop

- Stop DEX hanya stop guardian (tidak ada stop native): **hanya bekerja selama proses `taos run`
  hidup** (dan selama Pi menyala).
- `taos kill`: order baru ditolak seperti venue lain.
- `taos panic`: menutup posisi lewat swap jual **hanya bila swap live aktif**. Selama swap mati,
  penutupan ditolak venue (`... DEX positions must be closed manually`) dan CLI mencetak
  peringatan (di semua cabang panic: langsung, lewat daemon, atau didelegasikan; juga pada
  `taos kill`): tutup posisi DEX secara manual dari wallet, lalu jalankan
  `taos baseline --profile <p> --accept --yes` setelah saldo berubah di luar TAOS.

## 6. Rekonsiliasi

Saldo wallet dibaca dalam SATU `getMultipleAccounts`: akun wallet + ATA wallet untuk setiap mint
terdaftar (program Token dan Token-2022), `Decimal` eksak; ATA yang belum ada = 0. SOL = lamport
native + wSOL di ATA wSOL wallet (definisi yang sama dengan fill). Token di akun token BUKAN ATA
tidak dihitung; sebagai pengaman, saat start dan di `taos dex swaps` (butuh `taos signer` berjalan)
TAOS membaca semua akun token wallet per mint dan memperingatkan bila totalnya berbeda dari ATA. Saldo dibandingkan dengan posisi journal seperti venue
live lain (baseline operator B22). Selisih kecil SOL dari fee transaksi FAILED atau fee jual
tampil sebagai `dust_only`.
