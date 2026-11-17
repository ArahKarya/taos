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
  --train 90d --test 30d [--step 30d] [--holdout 30d] [--grid ...] [--objective ...] \
  [--max-dd 20] [--min-trades 10] [--csv wf.csv] [--json]
```

Opsi bersama: `--fee-bps`, `--slippage-bps` (bawaan 5). Strategi yang kebetulan bernama `sweep`,
`walkforward`, atau `run` dijalankan dengan `taos backtest run <nama>`.

### Fee bawaan per venue

- Run tunggal: `--fee-bps` bawaan tetap 10 (perilaku lama tidak berubah).
- Sweep dan walk-forward tanpa `--fee-bps`: fee taker venue paper profil, sumber yang sama dengan
  `taos run` (`runtime.paper_fee_bps`): fee bursa dari tabel CEX spot (Binance/Bybit/OKX 10,
  Indodax/Tokocrypto 20), perps Hyperliquid 4.5, DEX 30 (estimasi fee pool + jaringan).
  `--fee-bps` yang diberikan selalu menang.
- Kepala laporan selalu mencetak `Costs: fee X bps (asal) · slippage Y bps`; JSON memuat `fee_bps`,
  `fee_source`, dan `slippage_bps`.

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

## Sumber data: Data Hub dulu

Riwayat candle dibaca dari Data Hub lokal (`taos data`, `docs/data-hub.md`) bila hub menutupi
rentang (candle pertama <= awal, candle terakhir tidak tertinggal > 30 menit); selain itu dari cache
DuckDB + REST seperti sebelumnya. Hasil (teks dan `notes` di JSON) selalu menyebut sumbernya:
`data source: local Data Hub, real market history (...)` atau `data source: exchange public API
(market cache)`. Profil testnet memakai riwayat pasar nyata (mainnet) juga di jalur hub.

### Proxy harga perps: `--price-proxy binance-spot`

Hyperliquid hanya menyimpan ~5000 candle per interval, jadi backtest perps multi-tahun tidak punya
harga maupun ATR 1h: R12 (jarak likuidasi) menolak setiap order (`R12: liquidation distance cannot
be valued (no price/ATR)`) dan jendela walk-forward dilewati. Untuk menguji strategi dua arah
(`sides: both`) di 2021–2026, `run`, `sweep`, dan `walkforward` menerima opsi eksplisit:

```bash
taos backtest walkforward ema-trend-perps-4h --profile hl-perps-paper \
  --from 2021-01-01 --to 2026-01-01 --train 90d --test 30d --price-proxy binance-spot [--json]
```

- **Hanya bila diminta.** Tanpa opsi ini perilaku tidak berubah (riwayat dari venue perps). Hanya
  untuk profil yang venue paper-nya `market: perp`; profil spot ditolak. Hanya backtest: `taos run`,
  chart, dan dashboard tidak tersentuh.
- Simbol perps `BASE/QUOTE:SETTLE` (mis. `BTC/USDC:USDC`) dihargai dari `BASE/USDT` Binance spot di
  Data Hub lokal untuk SEMUA seri yang dibutuhkan mesin: timeframe strategi dan ATR 1h (R12/R18/R19).
  Basis berskala (`kPEPE` = 1000 PEPE) ditolak karena harga spot-nya salah skala.
- **Tanpa cadangan.** Bila hub tidak menutupi penuh rentang (termasuk warmup) satu seri saja, run
  gagal dengan pesan yang menyebut seri dan perintah `taos data backfill --symbol BTC/USDT
  --timeframe 1h --since ...`. Tidak pernah jatuh ke API bursa, dan satu run tidak pernah mencampur
  sumber. Cache `market.duckdb` tidak dibaca maupun ditulis.
- Aturan pasar (tick, lot, notional minimum) tetap diambil dari venue perps.
- Laporan teks mencetak baris `PRICE PROXY: ...` tepat di bawah judul (juga sebagai `Note:`), JSON
  memuat blok `price_proxy` (`source`, `series` perps <- spot per timeframe, `funding_simulated:
  false`, `basis_simulated: false`, `note`) dan catatan yang sama di `notes` (run).
- **Batas yang harus dipahami:** basis perps vs spot dan funding TIDAK disimulasikan (funding di
  backtest memang selalu 0). Strategi yang lama memegang posisi, terutama short saat funding
  negatif atau long saat funding tinggi, bisa jauh berbeda di perps sungguhan. Wick/likuidasi
  mengikuti spot Binance, bukan mark price Hyperliquid. Baca hasilnya sebagai uji ide arah harga,
  bukan perkiraan PnL perps.
- Registri percobaan (`strategy_trials`) tidak membedakan sumber data: run proxy dihitung sebagai
  percobaan strategi yang sama seperti run dengan riwayat perps (jumlah percobaan DSR ikut naik).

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

7. **Holdout akhir** (`--holdout 30d`): periode terakhir dipotong SEBELUM jendela direncanakan, dan
   data untuk semua jendela dipotong di awal holdout. Tidak ada run seleksi maupun test yang
   menerima candle holdout. Setelah semua jendela selesai, holdout dijalankan sekali dengan set
   yang dipilih **jendela train terakhir**, lalu dilaporkan di blok `HOLDOUT` terpisah (tidak ikut
   kurva OUT-OF-SAMPLE). Kenapa jendela terakhir, bukan set yang paling sering terpilih: itulah set
   yang akan dipasang operator saat itu, dipilih dengan aturan yang sama seperti setiap jendela,
   jadi holdout menilai prosedurnya apa adanya; set terbanyak adalah agregat yang tidak pernah
   diuji sebagai satu keputusan dan butuh aturan seri tambahan. Bila jendela terakhir flat atau
   dilewati, holdout juga flat (tidak ada keputusan untuk diuji). `--holdout` harus kelipatan
   timeframe dan menyisakan ruang untuk minimal satu jendela.
8. **Cakupan riwayat.** Sebagian venue hanya menyimpan riwayat pendek (Hyperliquid ~5000 candle per
   interval, Indodax 1m sekitar 9 hari). Jendela (train atau test) dan holdout yang riwayat
   timeframe strateginya kurang dari 99% candle periode, atau yang riwayat ATR 1h-nya mulai setelah
   awal periode, **dilewati** dengan alasan dari catatan cakupan mesin backtest, dihitung flat, dan
   diringkas dalam satu peringatan. Lubang kecil (<= 1%) tidak melewatkan jendela, tetapi catatannya
   tetap muncul. Sweep tidak melewatkan apa pun, tetapi memperingatkan hal yang sama.

Candle dimuat sekali ke cache DuckDB (warmup terpanjang dari semua kombinasi) lalu dibagi ke semua
run. Setiap run memakai journal SQLite di memori yang baru, jadi run saling lepas. `--jobs N`
memakai satu pool proses (`spawn`) untuk semua jendela; data dikirim sekali per proses lewat
initializer. Urutan dan hasil identik dengan `--jobs 1`.

## Membaca laporan

- **OUT-OF-SAMPLE** adalah satu-satunya angka kinerja (B48). Buy & hold dihitung di periode test
  yang sama, dimajemukkan, bobot sama per simbol, dengan fee dan slippage yang sama.
- **DIAGNOSTIC** menampilkan return in-sample set terpilih vs out-of-sample, juga per hari karena
  panjang train dan test berbeda. Penurunan besar dari in-sample ke out-of-sample = tanda overfit.
- **HOLDOUT** (bila `--holdout`): kinerja set jendela terakhir di periode yang tidak pernah dilihat
  seleksi, dengan buy & hold periode yang sama. Laporkan sekali; mengubah grid, objektif, atau
  periode setelah melihatnya menjadikannya in-sample.
- **DIAGNOSTIC** juga memuat, per jendela: rasio return per hari OUT/IN (`OOS/IS per day`; 1 = tidak
  menurun, dekat 0 atau negatif = keunggulan train tidak terbawa; kosong bila train tidak untung),
  peringkat dan skor train set terpilih, serta peringkat dan skor **tetangga grid**-nya (set yang
  berbeda tepat satu langkah di satu sumbu `--grid`). **Puncak tunggal** (`LONE SPIKE`): kurang dari
  separuh tetangga mencapai 50% skor train set terpilih (hanya dinilai bila skor > 0; tetangga
  yang tidak layak dihitung jelek). Ini peringatan overfit. Di bawahnya: berapa kali set terpilih
  berganti antar-jendela; lebih dari separuh transisi berganti memicu peringatan seleksi tidak
  stabil. Semua angka ini in-sample atau tentang proses seleksi, bukan kinerja.
- **Sweep** seluruhnya in-sample dan selalu diberi label begitu. Pakai untuk melihat kepekaan
  parameter (apakah tetangga set terbaik juga bagus), bukan untuk memperkirakan kinerja.
- Strategi multi-simbol dinilai sebagai satu portofolio (satu ekuitas, satu journal).
- Strategi `llm_*`: yang dievaluasi adalah versi `script`-nya; itulah baseline FR-EVAL-01. Versi LLM
  harus mengalahkannya setelah biaya LLM lewat A/B di paper/shadow (FR-EVAL-04).
- Filter `regime` (B52) deterministik dan ikut diputar. Sinyal `event` (model aux) dihapus dari
  salinan strategi dengan catatan `event signal not backtested`; hasilnya strategi tanpa filter/pemicu
  event. Strategi wajib punya pemicu script (B52a), jadi selalu ada bagian yang bisa di-backtest.
- `--json`: semua uang dan rasio berupa string Decimal. `--csv` (sweep): satu baris per kombinasi,
  urut peringkat. `--csv` (walk-forward): satu baris per jendela (`kind=window`: periode, status
  ok/flat/skipped, set terpilih, metrik `train_*` in-sample, metrik `test_*` out-of-sample,
  `window_end_closes`, buy & hold, rasio per hari, `flags` = `skipped`, `flat`, `few_trades`,
  `lone_spike`, `set_changed`), lalu satu baris `kind=holdout` bila ada. Decimal sebagai string
  biasa.

## Pemeriksaan overfitting: Deflated Sharpe dan Monte Carlo

Setiap `run` dan `walkforward` menambah blok JSON `overfit` (dan satu baris `Overfit check:` di
terminal); `sweep` tidak, karena seleksi in-sample membuat nilainya tak bermakna.

- **Deflated Sharpe Ratio** (Bailey & López de Prado 2014): peluang Sharpe per trade itu nyata,
  dikoreksi jumlah percobaan (registri `strategy_trials`), skewness, kurtosis, dan panjang sampel.
- **Monte Carlo**: bootstrap 1000 kali atas trade tertutup (seed deterministik, CPU dibatasi):
  pita p5/p50/p95 max drawdown dan return, plus peluang rugi.
- Blok juga memuat `fee_bps`, `slippage_bps`, dan `period`. Galat tak terduga saat menghitung tidak
  membuang hasil backtest atau pencatatan percobaan: blok berisi `error`.

Batasan yang harus dipahami (DSR bukan bukti mutlak):

- Varians Sharpe ANTAR percobaan tidak tersimpan, jadi benchmark memakai varians penaksir Sharpe
  sendiri sebagai proksi. Bila percobaan sebenarnya lebih beragam, DSR terlalu optimis. Kait
  `trial_sharpe_var` siap dipakai bila varians sungguhan kelak dicatat.
- Percobaan dianggap independen dan return per trade i.i.d. Bootstrap membuang urutan asli
  (autokorelasi, klaster rugi), jadi pita drawdown condong optimis; baca sebagai batas bawah risiko.
- Registri menghitung konfigurasi, bukan jendela waktu. Gerbang autopilot menutup celah ini sebagian:
  tiap jendela backtest berbeda untuk teks strategi yang sama menambah jumlah percobaan DSR.

### Gerbang aktivasi autopilot

Konstanta kode di `src/taos/autopilot/overfit_gate.py` (agen/LLM tidak bisa mengubahnya; `dev_mode`
tidak berpengaruh). Di profil UANG SUNGGUHAN gerbang memblokir, di paper/testnet advisori (aktivasi
lolos, kode tercatat di jurnal keputusan dan terlihat di bukti LLM):

| Kode | Syarat lolos |
|---|---|
| `overfit_unchecked` | ada backtest atas teks yang PERSIS sama dengan blok `overfit` |
| `overfit_stale` | backtest selesai <= 30 hari lalu |
| `overfit_costs_low` | fee/slippage backtest >= fee venue paper profil / 5 bps |
| `insufficient_trades` | >= 30 observasi DSR |
| `overfit_dsr_low` | probabilitas DSR >= 0,95 |
| `overfit_drawdown_high` | p95 max drawdown Monte Carlo <= 25% |

Uang sungguhan: hanya walk-forward dengan jendela >= 90 hari yang dihitung, dan yang TERBURUK dari 3
job terakhir menentukan.

## Peringatan overfit

- **Multiple testing.** Makin banyak kombinasi dicoba, makin besar peluang set terbaik hanya
  beruntung. Laporan memperingatkan mulai 20 kombinasi; walk-forward mengurangi, tidak
  menghilangkan, bias ini (pemilihan objektif, rentang grid, dan periode juga keputusan yang
  di-tuning).
- **Sampel kecil.** Kurang dari 10 trade per jendela (atau total) diberi peringatan: metriknya
  hampir seluruhnya noise.
- **Jangan mengulang walk-forward sampai hasilnya bagus.** Setiap pengulangan dengan grid atau
  periode berbeda sama dengan melihat data test. Pakai `--holdout` untuk menyisihkan periode
  terakhir sebagai pemeriksaan akhir, lihat sekali, lalu lanjut ke paper.
- Backtest tidak mensimulasikan likuiditas tipis, data basi, funding historis perps, atau dampak
  harga DEX historis; lihat catatan di setiap laporan. Hasil backtest bukan jaminan hasil live.
