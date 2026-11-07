---
name: ema-trend-4h
description: Ikuti tren BTC/USDT di timeframe 4 jam dengan persilangan EMA 20/50 dan stop 2x ATR.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: ema_cross, fast: 20, slow: 50 }
stop: { type: atr_stop, period: 14, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 4h
# Lima menit setelah candle 4 jam (UTC) tertutup.
schedule: "5 */4 * * *"
---
# EMA trend 4h

**Masuk:** EMA 20 memotong ke atas EMA 50 pada candle 4 jam yang sudah tertutup.

**Stop:** 2 x ATR(14) di bawah harga masuk, dipasang sebagai stop proteksi segera setelah fill.

**Ukuran:** risiko 0,5% ekuitas sampai stop, dipotong ke batas `max_order_pct` profil.

**Keluar:** EMA 20 memotong ke bawah EMA 50, atau stop tersentuh.

**Jangan trading:** saat data pasar basi atau kill switch aktif (ditangani Risk Engine).

Status awal `draft`. Ubah menjadi `status: active` untuk menjalankannya di `taos run`.
