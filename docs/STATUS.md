# Status TAOS (per 2026-11-11, branch `chore/housekeeping-gaps` dari `integrasi-3`)

Ringkasan faktual (fase F0–F8). Keadaan terbaru (U1–U5, Q1, R2, A1, deploy Pi) ada di
`docs/HANDOFF.md`. Rincian per fase ada di kriteria penerimaan `docs/specs/*.md`; keputusan di
`docs/04-keputusan-brainstorm.md`.

## Selesai (kode + test di repo)

| Area | Isi | Bukti |
|---|---|---|
| F0-B fondasi | config, profil, secrets, logging ber-redaksi, journal SQLite + migrasi, `taos doctor` | `tests/integration/journal/test_db.py`, `tests/integration/obs/`, `tests/integration/test_doctor.py` |
| F1 agent core | agent loop, provider, prompt beku, registry tool, persist-before-execute | `tests/integration/test_chat.py`, `tests/integration/core/test_crash_injection.py` |
| F2 paper | Risk Engine R1–R19, OMS, stop guardian, paper venue, evaluasi | `tests/unit/risk/`, `tests/integration/oms/`, `tests/acceptance/test_s2_fast_drop.py` |
| F3 CEX | Binance spot shadow/live_micro, rekonsiliasi 60 s, S6, unit systemd | `tests/integration/test_live_runtime.py`; S6 testnet tercatat di commit `b882307` (#58) |
| F3 sisa (B50) | Bybit, OKX, Indodax, Tokocrypto: **data publik** untuk paper/shadow | `tests/integration/test_cex_public_venues.py` |
| F4 otomasi | RPC Unix socket, scheduler, Telegram (Bot API mentah), notifikasi, laporan | `tests/integration/gateway/`, `tests/acceptance/test_s3_kill_panic.py` |
| F5 kecerdasan | memori, skill komposabel, kurator, sub-agent (3 role), kompresi | `tests/acceptance/test_s5_curator.py` |
| F6 / F6L | paper perps Hyperliquid; adapter live Hyperliquid (testnet), dead-man `scheduleCancel` | `tests/acceptance/test_s6_perps.py`, `tests/acceptance/test_s7_hyperliquid_live.py` |
| F7 | paper DEX Solana (Jupiter) dan EVM Base (Uniswap v3 Quoter); signer Solana terpisah; venue Solana live (jalur devnet) | `tests/acceptance/test_s8_dex.py`, `tests/unit/signer/` |
| F8 | dashboard web hanya-baca, backtest walk-forward, papan pipeline multi-agent | `tests/integration/dashboard/`, `tests/integration/backtest/`, `tests/integration/pipeline/` |
| Operator signals | dead-man heartbeat ke monitor eksternal (FR-SCH-06), notifikasi harga basi, peringatan guardian saat shutdown | `src/taos/heartbeat.py`, `tests/unit/test_heartbeat.py` |
| Kill switch otomatis | rekonsiliasi tak selesai, clock drift, state risiko tak terbaca (PRD 8.3) | `tests/integration/oms/`, runbook bagian 6 |
| Gateway `edit_message` (FR-GW-01) | placeholder "Thinking..." diedit menjadi jawaban; gagal edit = kirim pesan baru | `tests/integration/gateway/test_agent_chat.py`, `test_telegram.py` |
| Docker (NFR-07, B55) | Dockerfile non-root + contoh compose; Pi tetap systemd | `tests/unit/test_docker_image.py` (validasi statis; image belum pernah dibangun di repo ini) |
| Test tanpa jaringan | penjaga socket/DNS autouse di `tests/conftest.py` (kecuali tanda `network`) | `tests/network_guard.py`, `tests/unit/test_network_guard.py` |

## Terblokir oleh hal di luar kode

| Item | Kenapa | Issue |
|---|---|---|
| Reboot Pi sungguhan (urutan jaringan/jam saat boot) dan `systemctl enable` | butuh operator me-reboot Pi saat bebas dari pekerjaan lain | #59 |
| 72 jam tanpa job ganda (F4) | uji berjalan sejak 10 Nov 10:07 WIB; diperiksa paling cepat 13 Nov | #72 |
| Uji testnet Hyperliquid F6L-4 | akun operator belum punya saldo testnet | #120 |
| Shadow 7 hari di akun asli, live_micro Binance (F3) | butuh akun berdana dan waktu berjalan; operator belum punya dana | — |
| Selftest devnet signer → kirim → konfirmasi (F7) | manual/opsional; butuh operator menjalankan `taos signer` dengan SOL devnet dari faucet; belum tercatat | — |
| Paper DEX dengan quote Jupiter **nyata** end-to-end (F7) | bagian test lulus (S8 dengan quote tiruan); jalan sungguhan ke API Jupiter belum tercatat | — |

## Sengaja ditunda / tidak dibangun

| Item | Alasan |
|---|---|
| Sub-agent `whale_onchain` | belum ada sumber data on-chain gratis yang dipilih (B31) |
| Swap mainnet Solana | `signer.allow_swap: false` sampai ada keputusan menguji mainnet; tanpa dana (B45) |
| Signer EVM dan live EVM | EVM hanya paper (B47) |
| Adapter live Bybit, OKX, Indodax, Tokocrypto | operator belum punya akun/kunci API; tanpa itu tidak bisa diuji (B50) |
| Mode `live` (alokasi penuh) | ditolak `taos profile promote` sampai modal live diputuskan (T3) |
| `taos kill --force-direct` | tidak terbukti aman dengan dua proses; analisis di `docs/runbook-pi.md` (FR-CLI-03) |
| Penurunan mode otomatis setelah kill berulang (PRD 9, opsional) | tidak ada jalur turun mode yang aman; shadow tidak bisa menutup posisi live; analisis di runbook |
