# Kandidat strategi (13 Nov 2026)

Lima strategi `draft` yang memicu lebih sering daripada contoh `ema-trend-4h`, dirakit dari
pustaka sinyal bawaan. Semuanya **berstatus draft**: tidak ada yang berjalan sampai operator
mengaktifkannya dari dashboard (layar Strategi) atau mengubah `status:` di `SKILL.md` profil.

## Hasil backtest dan uji edge (Q1)

Fee 10 bps + slippage 5 bps per fill, 1000 simulasi entry acak, 1 konfigurasi per strategi.
Return kecil karena ukuran posisi dibatasi risiko 0,5% per trade dan `max_order_pct` 2%.

| Strategi | Pasar · periode | Return | Max DD | Trade (episode) | Win | Buy & hold | Edge vs acak |
|---|---|---|---|---|---|---|---|
| `ema-trend-4h` (contoh lama, pembanding) | BTC/USDT spot · 13 Nov 2025 → 13 Nov 2026 | −0,05% | 0,42% | 20 (13) | 30% | −29,91% | data kurang (p 0,37) |
| `rsi-reversion-1h` | sama | −1,10% | 1,32% | 133 (58) | 43% | −29,91% | **mirip acak** (p 0,77) |
| `rsi-reversion-uptrend-1h` | sama | −0,03% | 0,13% | 7 (7) | 71% | −29,91% | data kurang (p 0,38) |
| `breakout-20-4h` | sama | −0,30% | 0,74% | 28 (20) | 25% | −29,91% | **mirip acak** (p 0,57) |
| `ema-trend-filtered-1h` | sama | −0,06% | 0,12% | 8 (7) | 38% | −29,91% | data kurang (p 0,46) |
| `breakout-48-1h-perps` | BTC perps Hyperliquid · 25 Apr → 13 Nov 2026 | −0,12% | 0,58% | 59 (52) | 17% | −7,97% | **mirip acak** (p 0,31) |

### Tambahan: `rsi-reversion-1m-conservative` (dinilai tiap menit)

Permintaan operator: analisis sesering mungkin (keputusan dari candle 1 menit tertutup; cron
TAOS bersatuan menit, jadi 1 menit adalah batas yang bermakna). Risiko 0,25% per trade.

| Biaya | Periode | Return | Max DD | Trade (episode) | Win | Buy & hold | Edge vs acak |
|---|---|---|---|---|---|---|---|
| 10 + 5 bps | 14 Okt → 13 Nov 2026 | −0,06% | 0,07% | 15 (10) | 33% | −14,34% | data kurang (p 0,013) |
| 0 (seperti testnet) | sama | +0,03% | 0,01% | 12 (9) | 58% | −14,08% | data kurang (p 0,011) |

Diaktifkan di profil `binance-testnet` (live_micro, Binance Spot Testnet, uang mainan) untuk
mengumpulkan trade nyata yang bisa dinilai Q1. Di uang sungguhan, fee timeframe 1 menit memakan
hampir semua hasil.

### Tambahan: `rsi-reversion-1m-aggressive` (dinilai tiap menit, khusus testnet)

Permintaan operator (14 Nov): trade sesering mungkin di testnet untuk melihat alur penuh. RSI(7)
< 30 masuk, RSI > 50 keluar, stop 2% (pct), risiko 0,5%. Backtest 7 hari (6 → 13 Nov 2026,
fee 10 + 5 bps): 257 trade, return −1,32%, max DD 1,32%, win rate 0,8%. Biaya per putaran
(±0,3%) lebih besar dari pantulan RSI 1 menit; **jangan dipakai di luar testnet**.

Catatan live (Pi, 14 Nov): stop 1% ditolak R18 (jarak minimal 0,5 x ATR **1 jam** ≈ 1%), jadi
dinaikkan ke 2%. **Bug backtest yang diketahui:** backtest strategi 1 menit hanya memuat candle
1 menit, sehingga ATR 1 jam untuk R18 tidak ada dan pemeriksaan jarak stop terlewati; hasil
backtest timeframe kecil bisa lebih optimistis daripada live.

## Kesimpulan

- **Belum ada kandidat yang punya edge.** Tiga strategi dengan data cukup (≥ 20 episode)
  hasilnya tidak bisa dibedakan dari masuk pasar secara acak.
- Pasar BTC turun ±30% dalam periode spot. Strategi long-only kehilangan sedikit, jauh lebih
  kecil dari buy & hold, karena batas risiko dan stop bekerja, bukan karena ada keahlian.
- Strategi dengan filter (`rsi-reversion-uptrend-1h`, `ema-trend-filtered-1h`) terlalu jarang
  memicu untuk dinilai. Win rate 71% dari 7 trade adalah contoh hasil yang **tidak** boleh
  dipercaya.

## Langkah berikutnya yang disarankan

1. Jalankan **walk-forward** dari dashboard untuk kandidat yang menarik. Setiap variasi yang
   dicoba tercatat di registri percobaan dan mengetatkan koreksi p.
2. Bila ingin mengumpulkan data nyata tanpa risiko, aktifkan 1–2 kandidat di profil paper
   (`hl-perps-paper` untuk perps) dan biarkan Q1 menilai dari journal.
3. Ide berikutnya untuk diuji: filter volatilitas (`vol_lookback`), timeframe 15m untuk sampel
   lebih besar, dan short di perps saat tren turun.

Hasil ini **in-sample satu periode**, bukan perkiraan kinerja masa depan.
