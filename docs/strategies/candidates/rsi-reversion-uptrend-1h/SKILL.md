---
name: rsi-reversion-uptrend-1h
description: RSI jenuh jual 1 jam hanya saat tren besar naik (close > EMA200 yang menanjak); keluar saat RSI > 55.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: rsi_reversion, period: 14, low: 30, high: 55 }
  - { type: regime, trend_ema: 200, trend_slope_bars: 10 }
stop: { type: atr_stop, period: 14, mult: 2.5 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 1h
schedule: "2 * * * *"
---
# RSI reversion dengan filter tren 1h

Sama dengan `rsi-reversion-1h`, tetapi hanya membeli koreksi di dalam tren naik (filter `regime`
EMA 200). Tujuannya menghindari "menangkap pisau jatuh" saat pasar turun panjang.
