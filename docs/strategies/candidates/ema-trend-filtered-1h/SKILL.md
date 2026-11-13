---
name: ema-trend-filtered-1h
description: EMA 12/26 cross di 1 jam, hanya saat gerak harga efisien (trending, ER20 >= 0,3) dan di atas EMA200.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: ema_cross, fast: 12, slow: 26 }
  - { type: regime, trend_ema: 200, er_period: 20, er_min: 0.3 }
stop: { type: atr_stop, period: 14, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 1h
schedule: "2 * * * *"
---
# EMA trend 1h dengan filter regime

Persilangan EMA lebih cepat dari contoh 4 jam, sehingga lebih sering memicu. Filter `regime`
membuang sinyal saat pasar menyamping (efficiency ratio rendah) atau di bawah EMA 200.
