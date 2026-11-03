# TAOS — Trading Agent Operating System: Rancangan

Status: **DIGANTIKAN** oleh `PRD-TAOS.md` v0.3 dan `04-keputusan-brainstorm.md`. Disimpan sebagai arsip rancangan awal.
Basis: pola di `01-spesifikasi-cleanroom.md` (P1–P18), diterapkan ke trading aset crypto.

## Keputusan yang sudah diambil

| Aspek | Keputusan |
|---|---|
| Pendekatan | Rebuild ramping, clean-room, tanpa kode Hermes |
| Bahasa | Python 3.12+ |
| Otonomi | Full auto, dibatasi risk engine deterministik |
| Venue | CEX via CCXT (termasuk Indodax/Tokocrypto), Hyperliquid perps, DEX on-chain |

## Prinsip desain TAOS

1. **LLM mengusulkan, kode deterministik memutuskan.** Agent tidak pernah memanggil API exchange
   secara langsung. Satu-satunya jalan ke pasar adalah `OrderIntent → RiskEngine → OMS → Venue`.
   Risk engine adalah kode biasa, bukan LLM, sehingga tidak bisa dibujuk.
2. **Batas risiko tidak bisa disentuh agent.** Limit dibaca dari file config read-only yang
   ditandatangani hash saat startup. Tidak ada tool yang bisa mengubah limit, kill switch, atau
   allowlist.
3. **Gagal berarti tertutup.** Data harga basi, venue error, saldo tidak cocok, atau risk check
   timeout berarti order ditolak.
4. **Setiap order bisa dilacak** ke sesi, pesan, dan alasan LLM yang menghasilkannya (trade
   journal ditautkan ke transcript).
5. **Paper dan live memakai jalur kode yang sama.** Yang berbeda hanya adapter venue, sehingga
   hasil paper representatif.
6. **Inti kecil** (P1). Strategi berupa skill/playbook, venue berupa plugin.

## Arsitektur

```
                 ┌─────────── Klien tipis (P18) ───────────┐
                 │  taos CLI   ·   Telegram   ·   Web/API  │
                 └──────────────────┬──────────────────────┘
                                    │ RPC / adapter (P16)
┌───────────────────────────── taosd (daemon) ─────────────────────────────┐
│  Scheduler (P14)        Pipeline board (P15)        Gateway (P16)        │
│      │                         │                          │              │
│      └──────────┬──────────────┴──────────────┬───────────┘              │
│                 ▼                             ▼                          │
│        ┌─── Agent core (P2) ───┐     Sub-agent analis (P8, read-only)    │
│        │ turn loop · LLM (P3)  │                                         │
│        │ prompt beku (P4)      │──► Tool registry + dispatch (P9)        │
│        │ kompresi (P5)         │        │ market · riset · journal       │
│        │ memori (P6) skill (P7)│        │ propose_order (satu-satunya)   │
│        └───────────────────────┘        ▼                                │
│                         ╔═══════ RISK ENGINE (deterministik) ═══════╗    │
│                         ║ pre-trade checks · limits · kill switch   ║    │
│                         ╚═══════════════════╤═══════════════════════╝    │
│                                             ▼                            │
│                     OMS (order lifecycle, idempotensi, rekonsiliasi)     │
│                                             ▼                            │
│        Venue adapters: paper · ccxt · indodax · hyperliquid · evm · sol  │
│                                                                          │
│  Market data (feed, cache OHLCV)    Journal DB (SQLite WAL+FTS, P17)     │
│  Signer terisolasi (proses terpisah, khusus DEX)   Logging redaksi (P17) │
└──────────────────────────────────────────────────────────────────────────┘
```

## Modul

| Modul | Pola | Tanggung jawab |
|---|---|---|
| `taos.core.loop` | P2 | Loop giliran berbasis fase dan verdict; persist-before-execute; anggaran iterasi; **interrupt = kill switch lunak** |
| `taos.core.gates` | P2 | Gerbang berhenti: memastikan agent sudah membaca hasil order/posisi sebelum menutup giliran |
| `taos.llm` | P3 | Profil provider + transport; `NormalizedResponse`; `call_aux(task=...)` untuk ringkasan berita/triage sinyal |
| `taos.prompt` | P4 | Prompt sistem beku per sesi (identitas, aturan risiko dalam bentuk teks, strategi aktif); harga live masuk lewat hasil tool |
| `taos.context` | P5 | Kompresi yang memangkas order book/OHLCV dulu; **posisi terbuka, order aktif, dan PnL wajib dipertahankan verbatim** |
| `taos.tools` | P9 | Registry, toolset, pipeline dispatch dengan hook pra/pasca |
| `taos.risk` | P10 (dikeraskan) | Risk engine deterministik; lihat bagian di bawah |
| `taos.oms` | — | State machine order (`proposed → approved → submitted → partial → filled/cancelled/rejected`); `client_order_id` idempoten; rekonsiliasi dengan venue |
| `taos.venues` | P11 | ABC `Venue`: `balances, positions, open_orders, place, cancel, fetch_fills`; implementasi paper/ccxt/hyperliquid/evm/solana |
| `taos.marketdata` | — | Feed REST/WebSocket, cache OHLCV (DuckDB/Parquet), deteksi data basi |
| `taos.journal` | P17 | DB `trades.db`: sinyal, intent, keputusan risk, order, fill, posisi, snapshot PnL; ditautkan ke `session_id` dan `message_id` |
| `taos.memory` | P6 | Provider memori trade: prefetch riwayat trade dan kondisi pasar serupa untuk simbol yang sedang dianalisis |
| `taos.skills` | P7 | Strategi sebagai playbook `SKILL.md`; **kurator berbasis performa** (arsip strategi dengan expectancy negatif, bukan hanya karena tak terpakai) |
| `taos.agents` | P8 | Sub-agent analis (teknikal, on-chain, sentimen) yang **tidak punya tool order** dan mengembalikan output terstruktur |
| `taos.scheduler` | P14 | Job pemindaian pasar; mode monitor (harga/funding/on-chain berubah → bangunkan agent); ledger eksekusi |
| `taos.pipeline` | P15 | Papan riset → sinyal → risk review → eksekusi; idempotensi sinyal |
| `taos.gateway` | P16 | Telegram: alert, `/status`, `/pnl`, **`/kill`**, `/resume`; webhook TradingView |
| `taos.config` | P13 | YAML + `.env` (hanya rahasia); **profil = akun/strategi** dengan kunci dan limit terpisah |
| `taos.obs` | P17 | Logging dengan redaksi kunci API, biaya LLM per strategi di samping PnL |
| `taosd` | P18 | Daemon pemilik; CLI sebagai klien |

## Risk engine (inti keselamatan)

Setiap `OrderIntent` melewati pemeriksaan berurutan. Satu pemeriksaan gagal berarti order ditolak,
alasannya dicatat di journal, dan agent menerima hasil-error.

| Pemeriksaan | Contoh default (bisa diatur per profil) |
|---|---|
| Kill switch global dan per venue | Aktif berarti semua order ditolak; pembatalan dan penutupan posisi tetap boleh |
| Allowlist simbol, venue, dan kontrak DEX | Hanya yang terdaftar |
| Ukuran per order | ≤ 2% ekuitas |
| Eksposur total dan per aset | ≤ 30% / ≤ 10% ekuitas |
| Leverage maksimum (perps) | ≤ 3x |
| Rugi harian / drawdown | −3% harian atau −10% dari puncak → kill switch otomatis |
| Laju order | ≤ N order per menit; pemutus sirkuit setelah N penolakan atau error beruntun |
| Kesegaran data | Harga > 10 detik → tolak |
| Deviasi harga / slippage | Limit price ≤ X% dari mid; slippage DEX ≤ Y% |
| Likuiditas | Ukuran ≤ Z% dari kedalaman order book |
| Rekonsiliasi | Saldo atau posisi lokal ≠ venue → tolak sampai sinkron |

Pengaman yang tidak bergantung pada risk engine:
- **Kunci API tanpa izin withdraw** (wajib, dicek saat startup jika venue mendukung).
- **Wallet DEX khusus dengan dana terbatas**; signer berjalan di proses terpisah dengan kebijakan
  sendiri (allowlist kontrak dan batas nilai per transaksi).
- **Dead-man switch**: jika daemon mati, order yang punya fitur cancel-on-disconnect dibatalkan
  (bila venue mendukung).

## Jalur rilis per venue

"Full auto" diterapkan bertahap per venue agar bug ditemukan dengan uang kecil:

1. **Paper**: simulasi fill dengan data live.
2. **Shadow**: intent dihitung dari akun live, tetapi tidak dikirim. Hasilnya dibandingkan dengan
   paper.
3. **Live mikro**: limit sangat kecil (mis. ekuitas yang dialokasikan USD 50–100).
4. **Live**: limit normal.

Kenaikan tahap memerlukan perintah eksplisit dari operator.

## Tahapan build

| Fase | Isi | Hasil yang bisa diverifikasi |
|---|---|---|
| **F0** | Kerangka proyek (uv, ruff, pytest), config dan profil, logging redaksi, skema `trades.db` | `taos doctor` lulus; test skema |
| **F1** | LLM layer, turn loop, registry tool, persistensi sesi | Agent menjawab dan memanggil tool dummy dari CLI |
| **F2** | Market data, **paper venue**, **risk engine**, OMS, tool `propose_order` | Agent trading paper end-to-end; test risk engine ≥ 90% coverage |
| **F3** | Venue CCXT (Binance/Bybit/OKX + Indodax/Tokocrypto), rekonsiliasi | Shadow lalu live mikro di satu CEX |
| **F4** | Scheduler + mode monitor, gateway Telegram (`/kill`, alert) | Scan terjadwal dan alert masuk ke Telegram |
| **F5** | Memori trade, skill strategi + kurator performa, sub-agent analis | Strategi playbook dipakai dan dievaluasi |
| **F6** | Hyperliquid perps (leverage, funding, liquidation guard) | Paper → shadow → live mikro |
| **F7** | DEX (EVM/Uniswap, Solana/Jupiter) dengan signer terisolasi | Paper → live mikro dengan wallet khusus |
| **F8** | Papan pipeline multi-agent, backtest harness, dashboard web | Opsional, setelah F0–F5 stabil |

Struktur awal repo:

```
taos/
├── pyproject.toml
├── docs/            # dokumen ini
├── src/taos/
│   ├── core/  llm/  prompt/  context/  tools/
│   ├── risk/  oms/  venues/  marketdata/  journal/
│   ├── memory/  skills/  agents/  scheduler/  pipeline/
│   ├── gateway/  config/  obs/
│   └── cli.py  daemon.py
├── skills/          # playbook strategi bawaan
└── tests/           # unit, integrasi (venue paper), e2e
```

## Risiko yang perlu disadari

- **LLM bisa salah atau berhalusinasi.** Karena itu semua batas ada di risk engine, bukan di prompt.
- **Biaya LLM** bisa melebihi profit pada timeframe kecil. Gunakan mode monitor dan model aux murah;
  biaya dilacak per strategi.
- **DEX dan perps** membawa risiko tambahan: kunci privat, MEV/sandwich, likuidasi, dan smart
  contract. Fasenya dibuat paling akhir dengan dana terbatas.
- **Regulasi**: trading aset kripto di Indonesia diawasi OJK (sebelumnya Bappebti). Pastikan
  venue dan pemakaianmu sesuai aturan yang berlaku.
- TAOS adalah alat. Tidak ada jaminan profit, dan backtest/paper tidak menjamin hasil live.
