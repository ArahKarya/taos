---
name: rsi-reversion-1m-conservative
description: Dinilai tiap menit - beli BTC/USDT hanya saat RSI(14) 1 menit sangat jenuh jual (<20), keluar saat RSI > 50; risiko 0,25%, stop 3x ATR.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: rsi_reversion, period: 14, low: 20, high: 50 }
stop: { type: atr_stop, period: 14, mult: 3 }
sizing: { type: risk_per_trade, pct: 0.25 }
symbols: [BTC/USDT]
timeframe: 1m
schedule: "* * * * *"
---
# RSI reversion 1 menit, konservatif

Dinilai setiap menit dari candle 1 menit yang sudah tertutup: **beli** hanya saat RSI(14) < 20
(jenuh jual dalam), **keluar** saat RSI > 50 atau stop 3 x ATR(14), selain itu **hold**. Risiko
0,25% ekuitas per trade (separuh kandidat lain). Dibuat untuk mengumpulkan trade testnet dengan
cepat agar bisa dinilai Q1; di uang sungguhan fee 1 menit sangat berat (lihat hasil backtest).
