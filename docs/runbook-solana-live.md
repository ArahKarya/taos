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
`venues.<v>.live_swaps_acknowledged: true`. Mengaktifkannya di mainnet butuh keputusan eksplisit
(B45); jangan lakukan sebagai bagian dari F7. Bila suatu saat aktif, yang dijamin kode:

- quote ExactIn dengan AMM yang dipin signer, tanpa platform fee; transaksi dari
  `POST /swap/v1/swap` (wrap/unwrap SOL, CU dinamis, fee prioritas <= `priority_fee_lamports`);
- signature + blockhash + lastValidBlockHeight dicatat di `solana_swaps` sebelum dikirim; status
  tidak pasti = order tetap SUBMITTED dan **tidak ada swap baru** sampai CONFIRMED/FAILED/EXPIRED;
- fill dari perubahan saldo transaksi, bukan quote; fee SOL (jaringan + sewa ATA) dicatat sebagai
  fee dalam SOL.

## 5. Kill, panic, dan stop

- Stop DEX hanya stop guardian (tidak ada stop native): **hanya bekerja selama proses `taos run`
  hidup** (dan selama Pi menyala).
- `taos kill`: order baru ditolak seperti venue lain.
- `taos panic`: menutup posisi lewat swap jual **hanya bila swap live aktif**. Selama swap mati,
  penutupan ditolak venue (`... DEX positions must be closed manually`) dan CLI mencetak
  peringatan: tutup posisi DEX secara manual dari wallet, lalu jalankan
  `taos baseline --profile <p> --accept --yes` setelah saldo berubah di luar TAOS.

## 6. Rekonsiliasi

Saldo wallet (SOL native dalam lamport + akun token SPL untuk mint terdaftar, `Decimal` eksak)
dibandingkan dengan posisi journal seperti venue live lain (baseline operator B22). Selisih kecil
SOL dari fee transaksi FAILED atau fee jual tampil sebagai `dust_only`. Saldo wSOL di ATA tidak
dihitung sebagai SOL.
