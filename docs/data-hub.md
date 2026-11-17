# Data Hub — datasheet pasar historis TAOS

Riwayat candle pasar SUNGGUHAN Binance spot milik TAOS sendiri, untuk chart, backtest, dan
belajar. Satu pohon parquet bersama semua profil, diisi dari sumber gratis tanpa kunci.

## Tata letak

```
TAOS_HOME/data/market/<source>/<SIMBOL>/<timeframe>/YYYY-MM.parquet
                      binance/BTC-USDT/1h/2024-01.parquet
TAOS_HOME/data/market/.hub.lock      # lock penulis (tersembunyi, 0600)
```

- `source` = `binance` (pasar mainnet publik, juga untuk profil testnet; lihat "Testnet").
- Simbol aman untuk nama folder: `BTC/USDT` menjadi `BTC-USDT`. Semua nama divalidasi (huruf
  besar/angka saja), jadi config/CLI/RPC tidak bisa menyelinap keluar dari pohon.
- Satu berkas = satu bulan UTC. Bulan tertutup yang lengkap dari arsip resmi diberi segel
  (`taos_seal` di metadata parquet): celah di dalamnya adalah celah bursa dan tidak dicoba ulang.
- Kolom: `open_time` (`TIMESTAMP` UTC), `open/high/low/close` `DECIMAL(18,8)`, `volume`
  `DECIMAL(38,8)`. Harga eksak (tanpa float). Desimal lebih dari 8 digit ditolak, tidak dibulatkan.
- Hanya candle TERTUTUP yang pernah ditulis. Isi deterministik (urut waktu, ZSTD, satu thread):
  masukan sama menghasilkan byte sama. Penulisan atomik: berkas `.tmp` di folder yang sama, fsync,
  `rename`; pembaca tidak pernah melihat berkas setengah jadi.
- Membaca: `read_parquet` DuckDB dari proses mana pun (tanpa lock), lalu divalidasi (urutan naik
  tegas, tanpa duplikat, OHLC masuk akal, grid timeframe). Berkas rusak dilewati oleh pembaca
  cakupan dan ditulis ulang oleh sinkron berikutnya; `taos data status --verify` melaporkannya.

## Sumber dan keamanan data

Urutan per bulan (dari bulan pertama bursa, lama ke baru, jadi berhenti kapan pun = awalan utuh):

1. **Arsip bulanan** `data.binance.vision/data/spot/monthly/klines/<SYM>/<tf>/<SYM>-<tf>-YYYY-MM.zip`.
   - `.CHECKSUM` (sha256) diunduh dulu dan WAJIB cocok; tanpa checksum = arsip dianggap tidak ada.
   - Zip hanya dibuka setelah checksum cocok: tepat satu anggota bernama `<SYM>-<tf>-YYYY-MM.csv`
     (tanpa path/`..`/absolut/terenkripsi), ukuran unduhan dan hasil buka dibatasi (64 MiB),
     tanpa mengikuti redirect, hanya `https`.
   - Stempel waktu arsip spot berganti dari milidetik ke MIKRODETIK mulai 2025-01-01; keduanya
     dikenali (angka >= 1e14 = mikrodetik) dan dinormalkan. Baris dengan waktu di luar bulan,
     tidak sejajar grid, tidak urut/ganda, harga <= 0, atau OHLC tidak konsisten membuat SELURUH
     arsip ditolak (tidak ada data setengah).
2. **Arsip harian** (`/daily/`) untuk hari UTC utuh yang masih kosong di bulan berjalan (atau bulan
   yang arsip bulanannya belum terbit), bila kosongnya > 2 hari.
3. **REST** `data-api.binance.vision/api/v3/klines` (mirror data publik tanpa kunci; `api.binance.com`
   tidak dipakai) untuk sisa: kepala/ekor/lubang. Halaman 1000 candle, hanya candle tertutup.

Arsip gagal (404, checksum salah, zip/CSV tidak aman, tenggat unduhan 120 s) = bulan itu jatuh ke harian/REST; kodenya
(`checksum`, `archive`, `integrity`, `not_found`) tampil di kemajuan. Bulan tertutup yang arsip
bulanannya tidak ada baru disegel (`rest`) setelah 3 hari lewat akhir bulan.

Jam: "candle tertutup" ditentukan oleh jam SERVER Binance (`/api/v3/time`), bukan jam Pi (tanpa
RTC): candle baru dianggap tertutup bila `close + 2 detik <= jam server`. Di bulan berjalan, 10
candle terakhir SELALU diambil ulang dan menimpa yang tersimpan, jadi candle sebagian/salah tidak
bertahan; bulan berjalan tidak pernah dilewati hanya karena "jumlahnya lengkap".

Ban dan cooldown: HTTP 418/429 (REST) atau 403/418/429 (arsip) menghentikan SELURUH run (bukan satu
seri), tanpa percobaan ulang tak bertempo. Cooldown dicatat di `data/market/.cooldown` (0600) =
`Retry-After` bila ada, minimal 5 menit (429) atau 1 jam (418/403), maksimal 3 hari. Selama cooldown
CLI dan job tidak meminta apa pun (CLI exit 4, job mencatat "cooling down"). Untuk membukanya lebih
awal secara sadar: hapus berkas `.cooldown`.

Tempo (supaya IP Pi tidak diblokir): jalur laju geser `RateLane` (pola yang sama dengan halaman
backtest): REST 2 halaman/detik, unduhan arsip 4/detik (env `TAOS_DATAHUB_PAGES_PER_S`,
`TAOS_DATAHUB_ARCHIVES_PER_S`, 1..10). Idempoten dan bisa dilanjutkan: bulan tersegel/lengkap
dilewati tanpa jaringan.

## Config (hanya operator)

```yaml
datahub:
  enabled: true          # job daemon (segarkan tiap 15 menit)
  auto_backfill: true    # job juga mengisi riwayat yang belum ada (bertahap)
  timeframes: [1m, 15m, 1h, 4h, 1d]   # bawaan; boleh 5m
  extra_symbols: []      # simbol spot Binance tambahan (BASE/QUOTE)
```

Himpunan simbol = allowlist venue spot-Binance profil (venue `exchange: binance` atau tanpa nama
bursa, `market: spot`, bukan DEX) + `extra_symbols`. Profil perps/IDR/DEX tidak menambah apa pun.
Bawaan aman untuk CLI tanpa profil yang cocok: `BTC/USDT`. `datahub` ada di `settings.fields.CLI_ONLY`
(layar web tidak menulisnya) dan tidak ada tool agent yang menulis config.

## CLI

```bash
taos data status [--verify] [--json]
taos data backfill [--symbol BTC/USDT] [--timeframe 1h] [--since 2022-01-01] [--profile P] \
                   [--budget-minutes N] [--refresh-only]
taos data export --symbol BTC/USDT --timeframe 1h --from 2024-01-01 --to 2024-02-01 --csv out.csv [--force]
```

- `status`: rentang, jumlah, celah, ukuran, waktu update per seri (hanya baca; seri di config yang
  belum ada datanya tampil kosong). `--verify` membaca tiap bulan dengan validasi penuh.
- `backfill`: satu penulis sekaligus (lock); exit 3 bila ada penulis lain. Tanpa `--symbol` =
  gabungan semua profil di `TAOS_HOME`. Urutan timeframe kasar dulu (1d, 4h, 1h, 15m, 1m), jadi
  chart punya data secepatnya.
- `export`: CSV bulan demi bulan (tidak memuat seluruh seri), harga teks desimal eksak, atomik,
  tidak menimpa tanpa `--force`.

Di Pi: `sudo -n -u taos env TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos data backfill` (dari `cd /tmp`).

## Job daemon

Job `data-hub` (scheduler, `*/15 * * * *` UTC) menjalankan `taos data backfill --profile <p>
--budget-minutes 13 --progress-json` di PROSES ANAK (`nice 10`, batas CPU 900 s dan heap 1,5 GiB lewat
`webactions.child_limits`, env minimal tanpa rahasia, tenggat 16 menit). Alasan proses anak: parsing
jutaan baris dan DuckDB tidak boleh berebut GIL dengan loop trading dan stop guardian. Backfill awal
berjalan bertahap lintas slot 15 menit (anggaran 13 menit per run; run berikutnya melanjutkan).
`auto_backfill: false` = hanya menyegarkan bulan terakhir seri yang sudah ada.

Kemajuan: anak mencetak JSON per baris; daemon memvalidasi ketat (kode pendek + angka saja) lalu
mencatat ke cincin aktivitas (Monitor Live, kind `data`, nama `hub_month`/`hub_series`, atribut
`symbol`, `timeframe`, `slot` = bulan, `count`, `error`). Kegagalan job hanya tercatat di ledger
scheduler; trading tidak terpengaruh.

## Testnet

Operator ingin riwayat pasar NYATA untuk backtest dan belajar. Hub selalu berisi pasar mainnet
Binance (testnet hanya meniru pasar dengan likuiditas dan wick palsu; lihat HANDOFF 14 Nov).
Backtest sudah memakai data publik mainnet untuk venue `paper` berbursa Binance, jadi profil
testnet memakai hub tanpa perubahan semantik. Trading live testnet tetap memakai quote testnet
di venue-nya; hub tidak pernah masuk jalur order/risiko.

## Backtest

`taos backtest`, job web, walk-forward/sweep, dan baseline `taos report` membaca hub LEBIH DULU bila:

- sumber backtest adalah Binance spot (`source.venue == "binance"`),
- candle pertama hub <= awal rentang (sejajar grid), dan
- candle terakhir hub tidak tertinggal lebih dari 30 menit dari batas atas yang bisa sudah tertutup
  (job menyegarkan tiap 15 menit; toleransi = dua run terlewat).

Celah dibedakan: celah di dalam bulan TERSEGEL = celah bursa (diterima, maksimal 1% candle atau 5
candle) dan disebut di catatan (`... missing candle(s) in sealed exchange gaps (accepted)`); celah
di bulan tak tersegel, melintasi bulan, bulan hilang, atau bulan yang tak terbaca = lubang hub:
tidak ditoleransi, backtest jatuh ke jalur lama. Selain itu jalur lama dipakai (cache DuckDB +
REST), tanpa perubahan perilaku. Hasil selalu memuat
catatan sumber: `data source: local Data Hub, real market history (BTC/USDT 1h, ...)` (plus jumlah
candle hilang bila ada celah bursa) atau `data source: exchange public API (market cache)`.
Parity: tes memastikan hasil dari hub sama dengan hasil dari API untuk data yang sama (angka sama;
teks desimal DuckDB `DECIMAL(38,18)` punya nol di belakang, hub 8 desimal). Hub rusak/tak terbaca =
jatuh ke jalur lama, bukan gagal.

Perps: `--price-proxy binance-spot` (opsi eksplisit backtest) memakai `BASE/USDT` hub sebagai harga
`BASE/USDC:USDC` untuk semua seri; di jalur ini hub yang tidak menutupi rentang = GAGAL, bukan
jatuh ke jalur lama. Funding dan basis tidak disimulasikan (lihat `docs/backtest.md`).

## Dashboard

- Layar `DATA` (CMD `DATA`, `g d`, `/data`): ringkasan dan tabel seri x timeframe (dari, sampai,
  candle, hilang, celah, ukuran, diperbarui). Hanya baca.
- `GET /api/v1/profiles/{p}/data/coverage`: membaca parquet langsung (grup `taos-ui`), cache 30 dtk,
  tanpa daemon dan tanpa jaringan. `root_ready:false` bila folder belum siap.
- Chart (`GET .../candles` lewat RPC `candles`): satu seri TIDAK PERNAH mencampur testnet dan
  mainnet. Hub (pasar nyata) hanya digabung dengan cache daemon bila sumber cache itu mainnet publik
  (`data-api.binance.vision` / `api.binance.com`). Sumber testnet atau tak dikenal: cache dipakai
  utuh bila ada isinya; bila cache kosong, seluruh seri dari hub dengan label `data_hub`. Cache
  daemon dilengkapi hub bila kurang dari `limit`,
  jadi semua timeframe punya data. Daemon tetap hanya membaca berkas lokal; dashboard tidak pernah
  meminta bursa. `source` jawaban: `daemon_cache`, `data_hub`, atau `daemon_cache+data_hub`.

## Izin dan deploy (Pi)

Dashboard berjalan sebagai user lain (`taos-dash`, grup `taos-ui`), jadi pohon hub harus terbaca
grup. Daemon tidak bisa memasang setgid (`RestrictSUIDSGID`; chmod tanpa bit itu justru
menghapusnya), jadi induknya dibuat saat deploy dan sisanya mewarisi:

```bash
sudo systemctl stop 'taos-run@*' 'taos-dashboard@*'   # daemon dulu, lalu dashboard; skrip menolak bila unit taos APA PUN aktif (tanpa --force)
sudo deploy/provision-dashboard-user.sh                               # membuat data/ dan data/market 2750
# manual setara: sudo install -d -o taos -g taos-ui -m 2750 /var/lib/taos/data /var/lib/taos/data/market
```

Skrip provisi berjalan sebagai root padahal pohon dimiliki `taos` (yang bisa menukar entri dengan
symlink): semua `chgrp`/`chmod`/`chown` pada pohon itu lewat `deploy/share_tree.py`
(`/usr/bin/python3 -I`; skrip dan pembantunya harus milik root dan tak bisa ditulis grup/lainnya):

- jalur dibuka dari `TAOS_HOME` komponen demi komponen dengan `O_NOFOLLOW` dan `dir_fd`; satu symlink
  di komponen mana pun = ditolak;
- perubahan lewat `fchown`/`fchmod` pada fd yang sudah diperiksa: berkas biasa atau folder milik uid
  `taos`, berkas hanya dengan SATU hardlink; entri tersembunyi tidak disentuh;
- target yang ADA tetapi ditolak menghentikan skrip dengan pesan (`.env`, `market.duckdb[.wal]`,
  token); target yang tidak ada diabaikan; pohon melaporkan jumlah entri yang ditolak;
- folder hub dibuat `runuser -u taos -- mkdir -p`, lalu diberi grup + 2750 lewat fd;
- `.env`/`market.duckdb[.wal]` dikencangkan ke 0600 dan grup `taos` SESUDAH semua pohon diproses;
  `.env` yang bukan milik `taos` menghentikan skrip sebelum apa pun diubah;
- `dashboard.token` diserahkan ke `taos-dash` lewat aksi `handover` (fd, satu hardlink, pemilik
  `taos` atau sudah `taos-dash`; selain itu ditolak), tanpa `chown` jalur; `chmod` soket lewat
  `runuser -u taos`. Butuh `python3` dan `runuser` (util-linux). Tanpa systemd (kontainer)
  pemeriksaan unit aktif dilewati.

Folder baru dibuat dengan umask 027 (0750 + setgid/grup warisan), berkas dichmod 0640. Tanpa induk
setgid (instalasi satu user, test) semuanya privat (0700/0600). `taos init` membuat pohon privat bila
belum ada dan tidak mengubah yang sudah diprovisikan. `taos doctor` (`shared_trees_readable`) kini
juga memeriksa pohon `data/` (batas `TREE_CAP` 2000 entri per pohon; folder dan berkas tersembunyi
tidak dibagi). Skrip provisi menolak symlink di `data/`.

## Belajar: memuat di pandas / notebook

DuckDB sudah menjadi dependensi TAOS dan membaca parquet langsung (tanpa pyarrow):

```python
import duckdb

con = duckdb.connect()  # memori; berkas hanya dibaca
df = con.sql("""
    SELECT open_time, open, high, low, close, volume
    FROM read_parquet('/var/lib/taos/data/market/binance/BTC-USDT/1h/*.parquet')
    WHERE open_time >= TIMESTAMP '2024-01-01'
    ORDER BY open_time
""").df()                       # DECIMAL -> float64 di pandas: cukup untuk analisis, bukan untuk uang
exact = con.sql("SELECT open_time, close FROM read_parquet('.../1h/*.parquet') LIMIT 3").fetchall()
# `exact` berisi decimal.Decimal tepat (mis. Decimal('43123.45000000'))
```

Alternatif: `taos data export ... --csv`, lalu `pandas.read_csv(..., dtype={"open": "string"})`. Waktu
`open_time` = awal candle, UTC tanpa zona (`df["open_time"].dt.tz_localize("UTC")` bila perlu).

## Perkiraan awal (BTC/USDT)

Terukur dari arsip nyata (Mac): 1m satu bulan = 6,8 MB CSV (zip 2,2 MB) -> 1,1 MB parquet, parse
~0,2 s, tulis ~0,2 s, puncak memori ~270 MB. Seluruh riwayat BTC/USDT sejak 2017-08 (~112 bulan):
parquet total ~120-140 MB (1m ~110 MB; 15m/1h/4h/1d beberapa MB), unduhan ~250 MB. Waktu di Pi:
terutama tempo (2 permintaan per arsip) dan unduhan; kira-kira 15-25 menit, yaitu 2 slot job
(anggaran 13 menit per run) atau satu `taos data backfill` manual. Penyegaran 15 menit: 5 permintaan
REST (+5 probe awal seri) dan beberapa detik CPU di proses anak.

## Batas dan catatan

- Hanya Binance spot; sumber/bursa lain butuh `source` baru (struktur folder sudah mendukung).
- Lubang asli bursa (maintenance) tetap lubang dan dilaporkan sebagai `missing`/`gaps`.
- Bulan berjalan tidak pernah tersegel; di bulan berjalan lubang dalam diminta ulang ke REST tiap
  run (jarang dan murah).
- DuckDB dibuka tanpa ekstensi (autoinstall/autoload/community mati), `memory_limit` (512 MB di
  penulis, 256 MB di pembaca dashboard) dan `lock_configuration` supaya setelan tak bisa diubah SQL.
- Cakupan dashboard: single-flight (satu pemindaian sekaligus), daftar seri dipotong sebelum parquet
  dibuka, nama berkas selain `YYYY-MM.parquet` tidak pernah diberikan ke DuckDB.
- Proses anak job: SIGTERM lalu SIGKILL ke grup setelah masa tenggang 10 s; stdout dibaca dengan
  `readline` terbatas (baris > 4 KiB dibuang).
- Ekspor: berkas sementara `O_EXCL|O_NOFOLLOW` 0600; tanpa `--force` memakai `link` (gagal bila
  tujuan sudah ada, tanpa jendela cek-lalu-tulis).
- Hub bukan jalur trading: tidak ada impor dari `risk/`, `oms/`, `tools/`, `agents/`, `llm/`
  (diuji di `tests/architecture`).
