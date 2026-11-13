---
name: breakout-48-1h-perps
description: Breakout 48 candle 1 jam di Hyperliquid perps BTC, dua arah, leverage 2, hanya saat gerak efisien.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
sides: both
leverage: 2
signals:
  - { type: breakout, lookback: 48 }
  - { type: regime, er_period: 24, er_min: 0.3 }
stop: { type: atr_stop, period: 14, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDC:USDC]
timeframe: 1h
schedule: "2 * * * *"
---
# Breakout 48 jam, perps dua arah

Long saat menembus high 48 jam, short saat jebol low 48 jam (perps, B36), hanya saat efficiency
ratio 24 jam >= 0,3. Margin isolated, leverage 2 (di bawah batas 3x).
