---
name: macd-cross-vol-target-4h
description: Persilangan MACD 12/26/9 BTC/USDT 4 jam dengan filter garis nol dan ukuran vol_target yang menyesuaikan volatilitas.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: macd_cross, fast: 12, slow: 26, signal: 9, zero_filter: with_trend }
stop: { type: atr_stop, period: 14, mult: 2 }
# Ukuran: target volatilitas 0,5% ekuitas per candle, notional paling banyak 20% ekuitas.
sizing: { type: vol_target, target_pct: 0.5, max_pct: 20, method: atr, period: 14 }
symbols: [BTC/USDT]
timeframe: 4h
# Lima menit setelah candle 4 jam (UTC) tertutup.
schedule: "5 */4 * * *"
---
# MACD cross + vol_target 4h

**Masuk long:** garis MACD(12, 26) memotong ke atas garis sinyal (EMA 9 dari MACD) pada candle
tertutup, dan dengan `zero_filter: with_trend` MACD harus di atas nol (searah tren naik).

**Keluar:** MACD berada di bawah garis sinyal (keadaan, bukan hanya candle persilangan), atau stop
2 x ATR(14) tersentuh. Filter garis nol hanya menyempitkan MASUK; keluar tidak pernah ditahan.

**Short (cermin, perps `sides: both`):** persilangan turun saat MACD di bawah nol.

**Ukuran `vol_target`:** notional = ekuitas x 0,5% / (ATR(14) per harga masuk), dipotong 20% ekuitas.
Pasar liar mendapat posisi lebih kecil, pasar sepi lebih besar sampai plafon `max_pct`. Ini hanya
usulan: runner masih memotong ke `max_order_pct` profil dan Risk Engine (R8, R19, dst.) memutuskan
terakhir; strategi tidak punya jalur untuk menaikkan batas risiko. Volatilitas nol atau data kurang
= trade dilewati.

Status awal `draft`.
