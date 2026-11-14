---
name: bollinger-reversion-1h
description: Reversi ke rata-rata BTC/USDT 1 jam, beli saat close menembus ke bawah pita Bollinger bawah, keluar di pita tengah.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  - { type: bollinger_reversion, period: 20, std_mult: 2, exit: middle }
stop: { type: atr_stop, period: 14, mult: 2.5 }
sizing: { type: risk_per_trade, pct: 0.25 }
symbols: [BTC/USDT]
timeframe: 1h
# Lima menit setelah candle 1 jam (UTC) tertutup.
schedule: "5 * * * *"
---
# Bollinger reversion 1h

**Masuk long:** close candle 1 jam yang sudah tertutup MENEMBUS ke bawah pita bawah
Bollinger(20, 2 simpangan baku). Yang dihitung adalah persilangan, bukan keadaan: selama harga
tetap di bawah pita setelah candle persilangan, sinyal tidak berulang.

**Keluar:** close kembali ke pita tengah (SMA 20), atau stop 2,5 x ATR(14) tersentuh. Dengan
`exit: opposite` keluar baru di pita atas. Keluar memakai keadaan, jadi keluar yang gagal sementara
dicoba lagi di jadwal berikutnya.

**Short (cermin):** di profil perps dengan `sides: both`, close yang menembus ke atas pita atas
membuka short; short ditutup saat close kembali ke pita tengah (atau pita bawah bila `opposite`).
Di spot short diabaikan.

**Ukuran:** risiko 0,25% ekuitas sampai stop, dipotong ke `max_order_pct` profil; Risk Engine tetap
memeriksa R1-R19.

**Risiko strategi:** reversi ke rata-rata kalah di tren kuat (harga terus "menembus" pita). Pasangkan
dengan filter `regime` (`er_period`) bila perlu. Backtest: `taos backtest bollinger-reversion-1h
--profile <p> --from ... --to ...`.

Status awal `draft`; ubah menjadi `status: active` untuk menjalankannya di `taos run`.
