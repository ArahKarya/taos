---
name: rsi-reversion-1m-aggressive
description: Dinilai tiap menit - beli BTC/USDT saat RSI(7) 1 menit < 30, keluar saat RSI > 50; risiko 0,5%, stop 2%. Khusus testnet.
version: 1.0.1
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: rsi_reversion, period: 7, low: 30, high: 50 }
stop: { type: pct_stop, pct: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 1m
schedule: "* * * * *"
---
# RSI reversion 1 menit, agresif

Dinilai setiap menit dari candle 1 menit yang sudah tertutup: **beli** saat RSI(7) < 30,
**keluar** saat RSI > 50 atau stop 2% di bawah harga masuk (R18 mensyaratkan jarak >= 0,5 x ATR 1 jam, sekitar 1%), selain itu **hold**. Risiko 0,5% ekuitas per
trade. Permintaan operator: trade sesering mungkin di testnet untuk melihat alur penuh. Tanpa
filter tren. Di uang sungguhan fee 1 menit memakan hasilnya: jangan dipakai di luar testnet.
