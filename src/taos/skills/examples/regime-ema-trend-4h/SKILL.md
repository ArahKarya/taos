---
name: regime-ema-trend-4h
description: Persilangan EMA 20/50 BTC/USDT 4 jam yang hanya masuk saat regime pasar sedang tren naik dan volatilitas wajar.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  # Filter regime (B52): tidak pernah membuka posisi sendiri, hanya membatasi sisi yang boleh dibuka.
  - type: regime
    trend_ema: 200          # close di atas EMA 200 dan EMA 200 tidak turun -> hanya long
    trend_slope_bars: 5
    atr_period: 14
    vol_lookback: 100       # peringkat ATR(14) terakhir di antara 100 ATR terakhir
    vol_min_pct: "10"       # terlalu sepi: lewati
    vol_max_pct: "90"       # terlalu liar: lewati
    er_period: 20           # efficiency ratio: di bawah er_min dianggap pasar range
    er_min: "0.25"
  # Pemicu: EMA 20 memotong ke atas EMA 50 (semua pemicu harus setuju).
  - { type: ema_cross, fast: 20, slow: 50 }
stop: { type: atr_stop, period: 14, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 4h
# Lima menit setelah candle 4 jam (UTC) tertutup.
schedule: "5 */4 * * *"
---
# Regime + EMA trend 4h

**Masuk:** EMA 20 memotong ke atas EMA 50 pada candle 4 jam yang sudah tertutup, DAN filter
`regime` mengizinkan long:

- tren: close di atas EMA 200 dan EMA 200 tidak lebih rendah dari 5 candle sebelumnya;
- volatilitas: peringkat persentil ATR(14) terakhir di antara 100 ATR terakhir di pita 10–90%;
- tren vs range: efficiency ratio 20 candle (|close sekarang − close 20 candle lalu| dibagi
  jumlah |perubahan close|) minimal 0,25.

Bila salah satu komponen tidak setuju, sinyal EMA dicatat sebagai `ignored` dengan alasan regime.
Data kurang dari yang dibutuhkan = tidak ada sisi yang boleh dibuka (fail-closed).

**Keluar:** EMA 20 memotong ke bawah EMA 50, atau stop tersentuh. Regime tidak pernah menahan
atau memaksa keluar.

**Stop dan ukuran:** 2 x ATR(14), risiko 0,5% ekuitas, dipotong ke `max_order_pct` profil; Risk
Engine tetap memeriksa R1–R19.

**Backtest:** seluruh strategi ini deterministik, jadi bisa di-backtest penuh (FR-SKL-06):
`taos backtest regime-ema-trend-4h --profile <p> --from ... --to ...`.

**Varian event (B52):** tambahkan konfirmasi berita/makro yang diklasifikasi model aux, mis.

```yaml
  - type: event
    role: filter              # filter dan trigger sama: event hanya MENGONFIRMASI pemicu script
    topic: US macro and crypto ETF news
    min_confidence: "0.6"
    ttl_minutes: 240          # event kedaluwarsa paling lama 4 jam setelah diklasifikasi
    refresh_minutes: 60
    sources:
      - { channel: rss, url: "https://www.federalreserve.gov/feeds/press_all.xml" }
      - { channel: calendar, url: "https://nfs.faireconomy.media/ff_calendar_thisweek.json" }
```

Host feed harus ditambahkan operator di `research.rss.allowed_hosts` /
`research.calendar.allowed_hosts` dan kanalnya dinyalakan. Bagian `event` tidak di-backtest; tanpa
kunci LLM atau saat budget LLM harian habis, sumber `event` nonaktif dan strategi tidak masuk.

Event hanya mengonfirmasi (B52, diperbarui): long butuh EMA cross naik DAN event `bullish`; event
sendirian tidak pernah membuka posisi dan tidak pernah memicu atau menahan keluar (keluar tetap dari
EMA cross turun dan stop). Model hanya ditanya saat masuk benar-benar mungkin (ada sinyal script,
tidak memegang posisi), paling sering sekali per `refresh_minutes`, juga setelah restart.

**Perhatian (fail-closed):** sinyal `event` — `role: filter` maupun `trigger` — **memblokir semua
entri** selama tidak ada berita berarah yang segar dan cukup yakin. Hari tanpa berita relevan,
klasifikasi `neutral`, `confidence` di bawah `min_confidence`, event kedaluwarsa, feed kosong, atau
kanal mati semuanya berarti: strategi tidak masuk. Pakai `event` hanya bila memang ingin trading
HANYA saat berita mendukung arah sinyal.

Status awal `draft`. Ubah menjadi `status: active` untuk menjalankannya di `taos run`.
