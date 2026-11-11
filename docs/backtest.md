# Backtest: run tunggal, sweep, walk-forward (F2-9, F8/B48)

`taos backtest` memutar candle historis lewat StrategyRunner, Risk Engine, OMS, dan paper venue yang
sama dengan `taos run`. Hanya bagian `script` strategi yang diuji (FR-SKL-06); strategi
`llm_filter`/`llm_full` dijalankan sebagai versi `script`-nya.

## Perintah

```bash
# Run tunggal (perilaku lama, tidak berubah). Sama dengan `taos backtest run ...`.
taos backtest trend-btc --profile paper --from 2026-01-01 --to 2026-06-01 [--json]

# Sweep: semua kombinasi grid atas SATU periode (in-sample).
taos backtest sweep trend-btc --profile paper --from 2026-01-01 --to 2026-06-01 \
  --grid "signals.0.fast=10,20,30" --grid "stop.mult=1.5,2,3" \
  [--objective return|sharpe|expectancy] [--max-dd 20] [--min-trades 10] [--jobs 4] \
  [--csv sweep.csv] [--json]

# Walk-forward: pilih set di train, jalankan di test berikutnya, jahit hasil out-of-sample.
taos backtest walkforward trend-btc --profile paper --from 2025-06-01 --to 2026-06-01 \
  --train 90d --test 30d [--step 30d] [--grid ...] [--objective ...] [--max-dd 20] \
  [--min-trades 10] [--json]
```

Opsi bersama: `--fee-bps` (bawaan 10), `--slippage-bps` (bawaan 5). Strategi yang kebetulan bernama
`sweep`, `walkforward`, atau `run` dijalankan dengan `taos backtest run <nama>`.

### Grid

- `--grid jalur=v1,v2,...`; jalur titik ke frontmatter strategi, indeks list berupa angka
  (`signals.0.fast`, `stop.mult`, `sizing.pct`). Akar yang boleh: `signals`, `stop`, `sizing`,
  `sides`, `leverage`. Nama, simbol, venue, timeframe, dan jadwal tidak bisa disapu.
- Setiap nilai divalidasi skema `SKILL.md`. Nilai yang salah menggagalkan perintah. Kombinasi yang
  melanggar aturan lintas-field (mis. `fast >= slow`) dilewati dan dicantumkan di laporan.
- Maksimum **200 kombinasi**; lebih dari itu ditolak.
- Walk-forward tanpa `--grid` mengevaluasi strategi apa adanya di setiap jendela.

### Objektif seleksi

- `return` (bawaan): return bersih setelah fee. `sharpe`, `expectancy` bisa dipilih.
- Set dengan max drawdown di atas `--max-dd` (bawaan 20%) tidak pernah terpilih.
- Set dengan trade di periode seleksi kurang dari `--min-trades` (bawaan 10) juga tidak pernah
  terpilih: satu trade yang kebetulan untung besar bukan bukti. `--min-trades 0` mematikannya
  secara sadar. Bila tidak ada set
  yang layak di suatu jendela, jendela itu **flat** (tidak berdagang) dan diberi peringatan.
- Seri skor dimenangkan urutan grid, jadi hasil deterministik.

## Cara kerja walk-forward

0. `--from` harus sejajar dengan candle timeframe strategi; kalau tidak, perintah menolak dan
   menyarankan nilai yang sejajar.
1. Jendela: train `[s, s+train)`, test `[s+train, s+train+test)`, geser `--step` (bawaan = `--test`).
   `--step` lebih kecil dari `--test` ditolak (periode test tumpang tindih tak bisa dijahit); lebih
   besar diizinkan tetapi meninggalkan celah dan diberi peringatan. Panjang harus kelipatan
   timeframe strategi.
2. Setiap set dijalankan di train dengan data yang **dipotong** pada akhir train: candle yang belum
   tutup saat periode test dimulai tidak pernah diberikan ke seleksi.
3. Set terbaik dijalankan di test dengan data yang dipotong pada akhir test, mulai dari ekuitas
   awal profil dan posisi kosong.
4. Setiap run (train, test, dan sweep) menutup posisi yang masih terbuka di close candle
   terakhir lewat OMS, dengan fee dan slippage yang sama, sebagai trade `window_end`. Jumlah
   trade, win rate, dan expectancy jadi cocok dengan ekuitas; laporan menyebut berapa posisi yang
   ditutup paksa per jendela. Jendela berikutnya mulai flat dan membayar entry-nya sendiri.
5. Jendela tanpa candle (lubang data) dilewati dengan peringatan dan dihitung flat.
6. Kurva test dijahit secara majemuk: setiap jendela diskalakan ke ekuitas akhir jendela sebelumnya;
   PnL trade dan fee ikut diskalakan. Metrik headline dihitung dari kurva jahitan ini.
   Jendela flat mendapat titik ekuitas harian, dan Sharpe dihitung di grid harian penuh: hari
   tanpa titik (jendela flat, celah karena `--step` > `--test`) dihitung sebagai return nol, bukan
   dibuang.

Candle dimuat sekali ke cache DuckDB (warmup terpanjang dari semua kombinasi) lalu dibagi ke semua
run. Setiap run memakai journal SQLite di memori yang baru, jadi run saling lepas. `--jobs N`
memakai satu pool proses (`spawn`) untuk semua jendela; data dikirim sekali per proses lewat
initializer. Urutan dan hasil identik dengan `--jobs 1`.

## Membaca laporan

- **OUT-OF-SAMPLE** adalah satu-satunya angka kinerja (B48). Buy & hold dihitung di periode test
  yang sama, dimajemukkan, bobot sama per simbol, dengan fee dan slippage yang sama.
- **DIAGNOSTIC** menampilkan return in-sample set terpilih vs out-of-sample, juga per hari karena
  panjang train dan test berbeda. Penurunan besar dari in-sample ke out-of-sample = tanda overfit.
- **Sweep** seluruhnya in-sample dan selalu diberi label begitu. Pakai untuk melihat kepekaan
  parameter (apakah tetangga set terbaik juga bagus), bukan untuk memperkirakan kinerja.
- Strategi multi-simbol dinilai sebagai satu portofolio (satu ekuitas, satu journal).
- Strategi `llm_*`: yang dievaluasi adalah versi `script`-nya; itulah baseline FR-EVAL-01. Versi LLM
  harus mengalahkannya setelah biaya LLM lewat A/B di paper/shadow (FR-EVAL-04).
- `--json`: semua uang dan rasio berupa string Decimal. `--csv` (sweep): satu baris per kombinasi,
  urut peringkat.

## Peringatan overfit

- **Multiple testing.** Makin banyak kombinasi dicoba, makin besar peluang set terbaik hanya
  beruntung. Laporan memperingatkan mulai 20 kombinasi; walk-forward mengurangi, tidak
  menghilangkan, bias ini (pemilihan objektif, rentang grid, dan periode juga keputusan yang
  di-tuning).
- **Sampel kecil.** Kurang dari 10 trade per jendela (atau total) diberi peringatan: metriknya
  hampir seluruhnya noise.
- **Jangan mengulang walk-forward sampai hasilnya bagus.** Setiap pengulangan dengan grid atau
  periode berbeda sama dengan melihat data test. Sisihkan periode terakhir yang tidak pernah dipakai
  sama sekali sebagai pemeriksaan akhir, lalu lanjut ke paper.
- Backtest tidak mensimulasikan likuiditas tipis, data basi, funding historis perps, atau dampak
  harga DEX historis; lihat catatan di setiap laporan. Hasil backtest bukan jaminan hasil live.
