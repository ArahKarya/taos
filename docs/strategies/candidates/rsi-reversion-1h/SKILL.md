---
name: rsi-reversion-1h
description: Beli BTC/USDT saat RSI(14) 1 jam jenuh jual (<30), keluar saat RSI pulih (>55); stop 2,5x ATR.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: rsi_reversion, period: 14, low: 30, high: 55 }
stop: { type: atr_stop, period: 14, mult: 2.5 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 1h
schedule: "2 * * * *"
---
# RSI reversion 1h

**Ide:** harga yang turun terlalu cepat cenderung memantul. **Masuk:** RSI(14) di bawah 30 pada
candle 1 jam tertutup. **Keluar:** RSI di atas 55, atau stop 2,5 x ATR(14). Kandidat Q1: lolos
hanya bila uji edge vs acak minimal indikatif.
