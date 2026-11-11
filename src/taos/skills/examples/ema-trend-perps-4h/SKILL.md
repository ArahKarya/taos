---
name: ema-trend-perps-4h
description: Ikuti tren BTC perps Hyperliquid dua arah (long dan short) di 4 jam dengan EMA 20/50, stop 2x ATR, leverage 2x.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: ema_cross, fast: 20, slow: 50 }
stop: { type: atr_stop, period: 14, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDC:USDC]
timeframe: 4h
# Lima menit setelah candle 4 jam (UTC) tertutup.
schedule: "5 */4 * * *"
sides: both
leverage: 2
---
# EMA trend perps 4h (paper)

Hanya untuk profil paper perps (`venues.paper.market: perp`). Di venue spot, short diabaikan.

**Masuk long:** EMA 20 memotong ke atas EMA 50 pada candle 4 jam yang sudah tertutup.

**Masuk short:** EMA 20 memotong ke bawah EMA 50 saat tidak memegang posisi.

**Stop:** 2 x ATR(14) dari harga masuk: di bawah untuk long, di atas untuk short. Risk Engine (R12)
menolak order bila stop melewati harga likuidasi atau likuidasi terlalu dekat (< 3x ATR harian).

**Ukuran:** risiko 0,5% ekuitas sampai stop, dipotong ke batas `max_order_pct` profil.
Leverage 2x memperkecil margin yang dikunci, bukan memperbesar risiko per trade.

**Keluar:** long ditutup saat EMA 20 di bawah EMA 50; short ditutup saat EMA 20 di atas EMA 50;
atau stop tersentuh.

Funding per jam masuk PnL di `taos run`; backtest belum menghitung funding historis.
