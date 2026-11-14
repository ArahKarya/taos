---
name: donchian-turtle-perps-1d
description: Turtle Donchian BTC perps harian dua arah, masuk di kanal 20 hari, keluar di kanal 10 hari, dengan filter funding.
version: 1.0.0
status: draft
created_by: operator
decision_mode: script
signals:
  # Filter funding (perps): long dilarang bila funding > 0,01 %/jam, short dilarang bila < -0,01 %/jam.
  # Tanpa data funding tidak ada sisi yang dibuka (fail-closed).
  - { type: regime, funding_max_pct_hour: "0.01" }
  - { type: donchian_breakout, entry_lookback: 20, exit_lookback: 10 }
stop: { type: atr_stop, period: 20, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDC:USDC]
timeframe: 1d
# Lima menit setelah candle harian (UTC) tertutup.
schedule: "5 0 * * *"
sides: both
leverage: 2
---
# Donchian turtle perps 1d (paper)

Hanya untuk profil perps (`venues.paper.market: perp`); di spot komponen `funding` ditolak saat
validasi, bukan diabaikan.

**Masuk long:** close menembus high tertinggi 20 candle harian sebelumnya.
**Masuk short:** close jebol low terendah 20 candle sebelumnya (saat tidak memegang posisi).

**Keluar (kanal kedua, gaya Turtle):** long keluar saat close jebol low 10 candle terakhir; short
keluar saat close menembus high 10 candle terakhir. Kanal keluar lebih pendek daripada kanal masuk
(`exit_lookback <= entry_lookback`), sehingga keuntungan tren dikunci lebih cepat daripada sinyal
balik penuh. Stop 2 x ATR(20) tetap terpasang.

**Funding:** long yang dibuka saat funding terlalu positif membayar mahal tiap jam; short saat
funding terlalu negatif juga. Filter hanya membatasi posisi BARU, tidak pernah menahan keluar.
Backtest tidak punya data funding historis, jadi strategi ini tidak membuka posisi di backtest
(dicatat sebagai catatan hasil); nilai di paper/live ke depan.

**Ukuran:** risiko 0,5% ekuitas sampai stop, dipotong ke `max_order_pct`; Risk Engine memeriksa
R1-R19 dan leverage `<= risk.max_leverage`.

Status awal `draft`.
