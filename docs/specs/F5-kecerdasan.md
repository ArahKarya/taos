# Spesifikasi F5 — Kecerdasan

Spesifikasi mandiri untuk sesi coding F5. Baca file ini dan `CLAUDE.md`. Rujukan PRD hanya bila
perlu: 6.1 (FR-CORE-07/08), 6.9 (FR-MEM), 6.10 (FR-SKL), 6.11 (FR-SUB), 11.1 (`AnalystBrief`),
dan skenario S4/S5.

## Tujuan

Agent belajar dari trade-nya sendiri dan bekerja lebih efisien. Ia punya memori yang bertahan
antar-sesi, bisa melihat dan mengusulkan strategi, dan bisa mendelegasikan analisis ke sub-agent
spesialis. Kurator menilai strategi dari performa nyata. Sesi panjang tetap muat di jendela
konteks tanpa pernah meringkas angka posisi.

**Di luar cakupan F5:**
- eksekusi `scripts/*.py` dari folder skill, karena B18 tetap berlaku (lihat B32);
- role `whale_onchain`, ditunda ke F7 karena belum ada sumber data on-chain;
- papan pipeline multi-agent (F8).

**Kriteria penerimaan fase (PRD 13):**
- S4 dan S5 lulus;
- ada test yang membuktikan child tidak bisa memanggil `trade`;
- ada test yang membuktikan blok posisi/order hasil kompresi identik dengan state OMS.

## Keputusan F5 (operator, 2026-11-10)

1. **B28: kurator boleh menaikkan dan menurunkan status.**
   - Kurator berjalan mingguan sebagai job scheduler. Jalur statusnya `active → watch → archived` bila performa buruk, dan `watch → active` bila pulih.
   - Kurator tidak pernah mengaktifkan `draft`; itu wewenang operator (B30). Kurator juga tidak menghidupkan lagi `archived`, karena strategi arsip tidak menghasilkan data baru, dan tidak pernah menghapus.
   - Strategi yang di-pin dikecualikan.
   - Ada backup folder `skills/` sebelum kurator mengubah apa pun, dan laporan dikirim lewat Telegram.
2. **B29: agent menulis memori, dan review latar belakang aktif.**
   - "Catatan agent" (pelajaran pasar) ditulis langsung oleh agent lewat tool `memory`, dengan batas karakter.
   - "Profil operator" hanya diubah lewat usulan agent yang dikonfirmasi operator.
   - Review latar belakang berjalan tiap 10 giliran dengan model aux, dan budget dicek dulu.
   - Isi memori discan: tidak boleh memuat rahasia, dan teks dari sumber luar ditandai.
3. **B30: skill buatan agent hanya berstatus draft.**
   - Agent boleh membuat atau menambal `SKILL.md`. Status dipaksa `draft` dan `created_by: agent`.
   - Hanya operator yang mengaktifkan.
   - Strategi buatan agent hanya berjalan di profil `paper` sampai dipromosikan (FR-SKL-03).
4. **B31: tiga role sub-agent.**
   - `technical_scanner` memakai toolset `market`.
   - `macro_news` dan `sentiment` memakai toolset `research`.
   - Child tidak punya `trade`, `memory`, `delegate`, maupun pengirim notifikasi.
5. **B32: skrip kustom tetap tidak dieksekusi.** Sinyal strategi tetap dari pustaka bawaan (B18);
   folder `scripts/` dan `references/` hanya dibaca `skill_view` sebagai referensi.

## Struktur yang dibuat

```
src/taos/memory/   # catatan agent + profil operator, kontrak MemoryProvider, memori trade, review
src/taos/agents/   # delegate, role spesialis, AnalystBrief
src/taos/context/  # kompresi konteks + blok posisi/order/PnL dari OMS
src/taos/skills/   # + skill_view, skill_draft, kurator
```

## F5-1 Memori (FR-MEM-01..03)

- Dua catatan di `state.db`:
  - `agent_notes` (maks 2000 karakter);
  - `operator_profile` (maks 1000 karakter).
- Keduanya masuk ke prompt sistem sebagai **snapshot beku** saat sesi dibuat (FR-CORE-07), di slot
  "Memory snapshot" yang sudah ada.
- Tool `memory`:
  - `view`, `add`, `replace`, dan `remove` untuk catatan agent;
  - `propose_profile` untuk profil operator, yang perlu `/confirm` operator lewat Telegram atau CLI.
- Tulisan ditolak bila:
  - memuat pola rahasia (redaksi);
  - melebihi batas;
  - berasal dari hasil tool `untrusted` tanpa ditandai sebagai kutipan.
- Kontrak `MemoryProvider` (ABC) berisi `initialize`, `system_prompt_block`, `prefetch(query)`,
  `sync_turn`, `on_session_end`, `on_pre_compress`, dan `on_delegation`.
- Provider memori trade bawaan: `prefetch(symbol)` mengembalikan ringkasan N trade terakhir di
  simbol itu (alasan, hasil, durasi) dari journal. Ringkasan disuntikkan sebagai blok berpagar di
  pesan user, bukan di prompt sistem.

## F5-2 Review latar belakang (FR-MEM-04)

- Tiap 10 giliran agent (default `memory.review_every`), sebuah fork agent dijalankan dengan model aux:
  - fork meninjau trade yang selesai sejak review terakhir;
  - fork memperbarui catatan agent dan bisa membuat draft skill (B30);
  - toolset fork: `journal`, `memory`, `skill` (draft saja); tanpa `trade` dan tanpa pengirim notifikasi.
- Budget LLM dicek dulu. Hasil review dicatat (ringkas) dan dilaporkan di notifikasi level `all`.

## F5-3 Skill untuk agent (FR-SKL-02/03)

- Tool `skill_view(name)` memuat isi penuh `SKILL.md` dan daftar file `references/`.
- Tool `skill_draft(name, content)` membuat atau menambal skill:
  - frontmatter divalidasi dengan skema yang sama;
  - status dipaksa `draft` dan `created_by: agent`;
  - skill aktif milik operator tidak boleh ditimpa; agent harus membuat versi baru dengan nama lain.
- Loader menolak menjalankan strategi `created_by: agent` di profil non-paper meski statusnya
  `active` (fail-closed).

## F5-4 Kurator (FR-SKL-04, S5)

- Job scheduler mingguan `strategy-curator`, default Senin 08:30 WIB.
- Metrik dihitung dari journal per strategi, minimal 30 hari dan 20 trade selesai:
  - expectancy setelah fee dan biaya LLM;
  - win rate;
  - max drawdown.
- Turun:
  - `active → watch` bila expectancy < 0, atau drawdown > batas;
  - `watch → archived` bila tetap buruk di evaluasi berikutnya.
- Naik: `watch → active` bila expectancy > 0 dan drawdown di bawah batas pada dua evaluasi berturut-turut.
- Arti `watch`: strategi hanya boleh menutup posisinya dan tidak membuka posisi baru. Runner
  memuat `watch` khusus untuk exit.
- `pinned: true` di frontmatter: dilewati.
- Perubahan status:
  - ditulis ke frontmatter;
  - folder di-backup ke `skills/.backup/<tanggal>/` lebih dulu;
  - dicatat di tabel `strategy_status_events`;
  - dilaporkan lewat Telegram.

## F5-5 Sub-agent (FR-SUB-01..04)

- Tool `delegate(role, goal, context)` menjalankan child dengan prompt spesialis. Child berjalan
  tanpa memori, dengan toolset role-nya saja.
- Kedalaman maksimum 1. Paling banyak 4 child bersamaan. Anggaran iterasi child dipotong dari
  anggaran parent.
- Output child divalidasi sebagai `AnalystBrief` (11.1): `domain`, `bias`, `score` Decimal −1..1,
  `confidence` 0..1, `one_line_summary` ≤ 160 karakter, dan `red_flags`. Output tidak valid
  dihitung sebagai kegagalan child.
- Biaya LLM child dicatat ke sesi parent (FR-EVAL-03).

## F5-6 Kompresi konteks (FR-CORE-08)

- Dipicu saat estimasi token riwayat ≥ 50% dari `llm.context_window` (default 200000).
- Hasil tool besar dipangkas lebih dulu. Setelah itu riwayat lama diringkas model aux.
- Blok posisi terbuka, order aktif, dan PnL **tidak** diringkas LLM: blok itu dibangkitkan kode
  dari OMS lalu disuntikkan apa adanya. Prompt sistem tetap byte-identik.

## F5-7 Penerimaan

- **S4:** "kenapa beli SOL tadi pagi?" dijawab dari journal lewat `journal_search`/`journal_trade`
  dan memori trade, sebagai test integrasi dengan model tiruan.
- **S5:** 30 hari trade sintetis berexpectancy negatif. Kurator mengarsipkan strategi itu dan laporannya masuk antrian Telegram.
- Test membuktikan child `delegate` tidak bisa memanggil `trade`.
- Test membuktikan blok OMS hasil kompresi identik dengan state OMS.

## F5-8 Sumber sinyal `regime` dan `event` (B52, FR-SKL-05/06)

Ditambahkan sesudah F5 (12 Nov 2026). `signals:` sekarang menerima tiga jenis sumber; aturan
gabungannya: **masuk hanya bila semua pemicu setuju**, dan filter hanya mempersempit sisi yang
boleh DIBUKA. Keluar (sinyal keluar, stop, guardian) tidak pernah diblokir filter. Strategi wajib
punya minimal satu pemicu **script**; paling banyak satu sinyal `event`. Sesuai B52a, event LLM
hanya mengonfirmasi dan tidak pernah memutuskan sendiri.

| Sumber | Peran | Backtest | Kode |
|---|---|---|---|
| `ema_cross` / `rsi_reversion` / `breakout` | pemicu | ya | `skills/library.py` |
| `regime` | filter deterministik | ya | `skills/regime.py` |
| `event` | konfirmasi saja (`role` filter/trigger sama) | **tidak** (dilewati + catatan) | `skills/events.py`, `skills/event_feed.py` |

**`regime`** (candle tertutup saja, `Decimal`, tanpa dependensi baru). Komponen yang diisi digabung
dengan irisan; data kurang = tidak ada sisi (fail-closed):

- `trend_ema` (+ `trend_slope_bars`, default 5): close > EMA dan EMA sekarang ≥ EMA n candle lalu =
  hanya long; close < EMA dan EMA ≤ EMA n candle lalu = hanya short; campuran = tidak ada sisi.
- `vol_lookback` (+ `atr_period`, `vol_min_pct`, `vol_max_pct`): peringkat persentil ATR terakhir di
  antara `vol_lookback` ATR terakhir (mid-rank: seri datar = 50). Di luar pita = tidak ada sisi.
- `er_period` (+ `er_min`, default 0.3): efficiency ratio Kaufman = |close_t − close_{t−n}| / Σ
  |Δclose|. Di bawah `er_min` = pasar range = tidak ada sisi.

Contoh lengkap: `skills/examples/regime-ema-trend-4h/SKILL.md`.

**`event`**: `sources` (1–5 feed `rss`/`calendar` ber-https), `role` (`filter`/`trigger`), `topic`
(pola sempit, masuk prompt), `min_confidence` (default 0.6), `ttl_minutes` (default 240, maks 1440),
`refresh_minutes` (default 60).

- Kapan model ditanya: hanya bila masuk benar-benar mungkin (pemicu script memberi arah, simbol
  tidak sedang dipegang, sisi diizinkan `sides`/regime/status). Tanpa sinyal script atau saat
  memegang posisi, event tidak dipanggil dan tidak ada sisi yang boleh dibuka.
- Alur: event tersimpan yang masih berlaku dan lebih muda dari `refresh_minutes` dipakai ulang;
  yang lebih tua diklasifikasi ulang (event lama tetap dipakai sampai klasifikasi baru berhasil atau
  kedaluwarsa). Event dari spesifikasi lain (sidik jari sources/topic/role/ttl) tidak dipakai.
  Setiap percobaan (juga gagal/ditolak/feed kosong) dicatat di `signal_event_attempts` SEBELUM model
  dipanggil, sehingga paling sering sekali per `refresh_minutes` juga setelah restart. Item feed
  diambil lewat layanan riset (B53), dipagari `<untrusted-feed-data>` (tanda `<`/`>` dibuang, nama
  pagar dinetralkan tanpa peduli huruf besar/kecil), lalu diklasifikasi model aux
  (`llm.aux.event`, cadangan `llm.aux.summarize`).
- Skema balasan: tepat satu objek JSON `{bias: bullish|bearish|neutral, confidence: 0..1,
  expires_in_minutes: 1..1440, source_ids: ["s1", ...]}`, ≤ 2000 karakter. Teks tambahan, kunci lain
  (ukuran, stop, order), kunci ganda, tipe salah (confidence teks/boolean), NaN, dan id sumber yang
  tidak pernah diberikan ditolak. `confidence` diparse sebagai `Decimal`. Umur event =
  min(model, `ttl_minutes`) dan dihitung kode.
- Event disimpan di `signal_events` (state.db, migrasi 0011, beserta `signal_event_attempts`): bias, confidence, id dan asal sumber
  (URL/judul terpotong), model, biaya, waktu klasifikasi dan kedaluwarsa. Biaya panggilan juga
  dicatat ke `llm_costs` dengan `strategy_id` dan task `event_classify` (FR-EVAL-03), termasuk saat
  balasan ditolak.
- Fail-closed: tanpa kunci LLM, kanal riset mati, budget LLM harian habis (NFR-11), tanpa item feed,
  balasan ditolak, event kedaluwarsa/netral/di bawah `min_confidence`, atau penyedia error = sumber
  nonaktif = tidak ada sisi yang boleh dibuka. Strategi lain dan keluar posisi tetap berjalan.
- Event tidak bisa mengubah ukuran atau stop, tidak bisa membuka posisi sendiri, dan tidak bisa
  memicu keluar: hasilnya hanya `allowed` (bullish → long, bearish → short). Long butuh semua pemicu
  script long DAN event bullish; short (perps) butuh pemicu script bearish DAN event bearish. Ukuran
  dan stop dihitung kode; intent tetap lewat RiskEngine → OMS.
- Backtest: sinyal `event` dihapus dari salinan strategi dengan catatan "event signal not
  backtested (FR-SKL-06)". Strategi tanpa pemicu script ditolak skema (dan backtest).
- `taos skill activate` menampilkan catatan ini (tidak memblokir), memperingatkan bila lookback ×
  3 melebihi 1000 candle per fetch, dan menolak aktivasi bila kanal sumber mati atau host-nya tidak
  ada di allowlist.

## Kriteria penerimaan F5

- [x] CI (lokal) hijau. Coverage `memory/` 94%, `agents/` 93%, `context/` 93%; `risk/` dan `oms/` ≥ 95%.
- [x] Tidak ada test yang memanggil LLM sungguhan (semua model tiruan).
- [x] S4 (`tests/acceptance/test_s4_why.py`), S5 (`tests/acceptance/test_s5_curator.py`),
  child-tanpa-trade (`tests/integration/agents/test_delegate.py::test_child_cannot_call_trade`), dan
  blok-kompresi-identik (`tests/integration/context/test_compress.py::
  test_oms_block_in_the_compressed_history_is_exact`) lulus.

**F5 selesai 10 Nov 2026** (PR #95-#101 + #102). Kompresi dicek di awal giliran + pemangkasan
hasil tool tiap panggilan.

**Penutupan celah audit (11 Nov 2026, branch `feat/memory-hooks-delegate`):**
- FR-MEM-02: hook dipanggil lewat `MemoryManager` (kegagalan tiap provider dicatat, giliran jalan
  terus): `sync_turn` setelah giliran berstatus `completed` (`Agent.run_turn`, teks operator asli
  tanpa blok memori); `on_session_end` tepat sekali di `Agent.end_session` (exit `taos chat`,
  `/new` dan shutdown desk Telegram, sesi strategi); `on_pre_compress` sekali di
  `Compressor.maybe_compact` setelah diputuskan memadatkan dan sebelum model aux meringkas (teks
  yang dikembalikan disimpan berpagar di pesan ringkasan); `on_delegation(role, goal, summary)`
  saat brief child valid kembali (`Delegator`, Telegram + CLI). Signature `on_delegation` kini
  mengamati hasil child; child tetap tanpa memori. `NotesProvider`: hook no-op (catatan hanya
  ditulis eksplisit lewat tool, B29). `TradeMemoryProvider`: blok per simbol tidak diulang dalam
  sesi (ditandai terkirim di `sync_turn`, dilupakan di `on_pre_compress`/`on_session_end`);
  `on_delegation` no-op (brief bukan fakta trade). `initialize` belum dipanggil (belum ada
  provider yang butuh).
- FR-MEM-03: `memory/similar.py`, kondisi pasar serupa deterministik dari candle 1h tertutup
  sebelum entry (`LiveMarket.closed_candles`): bucket tren EMA20/50, RSI14, persentil ATR14/close,
  posisi di rentang 50 candle; jarak = jumlah selisih bucket, ditampilkan bila <= 1 (maks 3, plus
  PnL dan alasan keluar dari role order penutup). Dihitung saat dibutuhkan dari cache: tanpa
  migrasi journal.
- FR-SUB-01: `delegate` tersedia di `taos chat` lewat `build_delegator` yang sama dengan Telegram.
  `whale_onchain` tetap ditunda ke F7 (belum ada sumber data on-chain).
