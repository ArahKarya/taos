---
name: breakout-20-4h
description: Donchian breakout BTC/USDT 4 jam - beli saat close menembus high 20 candle, keluar saat jebol low 20 candle.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: breakout, lookback: 20 }
stop: { type: atr_stop, period: 14, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 4h
schedule: "5 */4 * * *"
---
# Breakout 20 candle 4h

Trend-following klasik (saluran Donchian). **Masuk:** close di atas high tertinggi 20 candle 4 jam.
**Keluar:** close di bawah low terendah 20 candle, atau stop 2 x ATR(14).
