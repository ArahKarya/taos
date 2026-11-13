# Runbook: TAOS di Raspberry Pi

Panduan menjalankan `taos run` 24/7 di Raspberry Pi 5 di rumah (keputusan B19). Satu layanan
systemd per profil. Semua perintah dijalankan lewat SSH sebagai user admin yang punya `sudo`.

## 1. Prasyarat

- Raspberry Pi 5, Debian/Raspberry Pi OS 64-bit (aarch64), disk SSD/NVMe (bukan kartu SD: journal
  SQLite ditulis terus-menerus).
- Python ≥ 3.12 (`python3 --version`).
- **Jam tersinkron.** Binance menolak request yang jamnya meleset (`-1021`). Pastikan
  `timedatectl` menunjukkan `System clock synchronized: yes`, lalu aktifkan penunggu sinkron agar
  layanan baru mulai setelah jam benar:

  ```bash
  sudo systemctl enable systemd-time-wait-sync.service
  ```

  Pi 5 punya RTC; tanpa baterai RTC, jam setelah listrik padam bergantung pada NTP.
- UPS kecil disarankan. Tanpa UPS, stop native di Binance tetap melindungi posisi selama Pi mati.

## 2. Jaringan (B19)

`api.binance.com` diblokir DNS oleh ISP di Indonesia: dari jaringan rumah, nama itu resolve ke
alamat palsu (`::1` atau `0.0.0.0`). TAOS **tidak** mengakali blokir ini. Jalur jaringan diatur
operator di level Pi (resolver DNS lain atau VPN), dan kepatuhan regulasi tetap tanggung jawab
operator (PRD 15).

Periksa sebelum mode shadow/live di akun asli:

```bash
getent hosts api.binance.com            # harus alamat publik, bukan ::1 / 0.0.0.0
curl -s -m 5 https://api.binance.com/api/v3/time
```

Testnet (`testnet.binance.vision`) biasanya tidak diblokir.

Hati-hati mengubah jaringan Pi dari jarak jauh. Ukur konektivitas sebelum dan sesudahnya, dan
segera kembalikan jika SSH/Tailscale putus.

## 3. Instalasi

```bash
# user layanan tanpa login; HOME = TAOS_HOME
sudo useradd --system --home-dir /var/lib/taos --create-home --shell /usr/sbin/nologin taos
sudo chmod 700 /var/lib/taos

# uv (manajer paket Python) untuk admin
curl -LsSf https://astral.sh/uv/install.sh | sh

# kode di /opt/taos (repo privat: clone dengan kredensial GitHub admin, atau salin dari laptop)
sudo mkdir -p /opt/taos && sudo chown "$USER" /opt/taos
git clone https://github.com/ArahKarya/taos.git /opt/taos
# Python sistem: venv tidak boleh menunjuk ke Python di HOME admin (layanan memakai ProtectHome)
cd /opt/taos && uv sync --frozen --no-dev --python /usr/bin/python3

# layanan
sudo install -m 644 deploy/taos-run@.service /etc/systemd/system/
sudo systemctl daemon-reload
```

Fungsi bantu untuk admin (tambahkan ke `~/.bashrc`). Semua perintah operator di bawah memakainya,
agar berjalan sebagai user `taos` dengan `TAOS_HOME` yang benar:

```bash
taos() { sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos "$@"; }
```

## 4. Profil dan kunci API

```bash
taos init binance-live
sudo -u taos nano /var/lib/taos/profiles/binance-live/config.yaml
```

Kunci API dibuat di Binance dengan izin **Spot trading saja**: tanpa withdraw, tanpa margin/futures.
Aktifkan IP whitelist bila alamat keluar Pi tetap (lewat VPN yang alamatnya berganti-ganti,
whitelist tidak bisa dipakai; tanpa withdraw, kebocoran kunci tetap tidak bisa menarik dana).

Ketik kunci **langsung di Pi**. Jangan kirim lewat chat, email, atau screenshot.

```bash
sudo -u taos nano /var/lib/taos/profiles/binance-live/.env
#   BINANCE_API_KEY=...
#   BINANCE_API_SECRET=...
sudo -u taos chmod 600 /var/lib/taos/profiles/binance-live/.env
```

Periksa, termasuk jaringan, jam, kunci, izin, dan stop native:

```bash
taos doctor --profile binance-live --live
```

Saldo yang sudah ada di akun sebelum TAOS dicatat sebagai milik operator saat start pertama (B22).
Modal TAOS adalah `equity_allocation` di config. Lihat dengan `taos baseline --profile binance-live`.

## 5. Menjalankan layanan

```bash
sudo systemctl enable --now taos-run@binance-live
systemctl status taos-run@binance-live
journalctl -u taos-run@binance-live -f        # log layanan
ls /var/lib/taos/profiles/binance-live/logs/  # log berkas TAOS (ber-redaksi)
```

Saat start, layanan menjalankan `taos doctor` (offline) lalu `taos run`. Jika doctor gagal, layanan
dicoba lagi tiap 15 detik. Lihat alasannya di `journalctl`.

Satu profil hanya boleh punya satu pemilik (`run.lock`). Jangan menjalankan profil yang sama di
laptop dan di Pi sekaligus, dan jangan menyalin journal (`trades.db`) yang sedang dipakai.

### Docker (opsional, NFR-07, B55)

**Pi tetap memakai systemd** (unit di `deploy/`). Docker hanya alternatif untuk mesin lain (mis.
VPS x86-64 atau ARM64); image tidak dibangun atau di-push otomatis dan tidak ada registry resmi.

- `Dockerfile` (root repo): multi-stage, `uv sync --frozen --no-dev` dari `uv.lock`, base
  `python:3.12.x-slim-bookworm` di-pin per tag, user non-root `taos` (uid/gid 10001),
  `TAOS_HOME=/var/lib/taos` sebagai volume, perintah `taos run --profile $TAOS_PROFILE`
  (default `paper`), `HEALTHCHECK` = `taos doctor` offline (sama dengan `ExecStartPre`).
- Tidak ada rahasia di image: `.env` tetap di folder profil di volume (600, milik uid 10001).
  `.dockerignore` mengecualikan `.git`, `tests`, `.venv`, `profiles`, `*.db`, `.env`, `*.key`.
- `deploy/docker-compose.example.yml`: layanan `run`, `dashboard` (port hanya `127.0.0.1:8787`),
  dan `signer` (opt-in lewat `--profile signer`, TAOS_HOME dan volume sendiri) sebagai tiga uid
  berbeda, root filesystem read-only, `cap_drop: ALL`, `no-new-privileges`.

```bash
docker build -t taos:local .
docker volume create taos-home
docker run --rm -v taos-home:/v alpine chown -R 10001:10001 /v     # sekali
docker run --rm -it -v taos-home:/var/lib/taos taos:local taos init paper
docker run -d --name taos-paper -v taos-home:/var/lib/taos -e TAOS_PROFILE=paper taos:local
docker exec taos-paper taos status --profile paper
```

`docker stop` mengirim SIGTERM (berhenti rapi, batas 60 detik di compose), sama dengan
`systemctl stop`. Jangan menjalankan profil yang sama di container dan di systemd sekaligus
(`run.lock`). Status validasi: Dockerfile dan compose hanya divalidasi statis
(`tests/unit/test_docker_image.py`, `docker compose config`); belum pernah dibangun dan
dijalankan di repo ini.

## 6. Operasi lewat SSH

| Tujuan | Perintah |
|---|---|
| Status, posisi, rekonsiliasi | `taos status --profile binance-live` |
| Stop order baru (stop tetap aktif) | `taos kill --profile binance-live` |
| Tutup semua posisi sekarang | `taos panic --profile binance-live --yes` |
| Hidupkan lagi setelah kill/panic | `taos resume --profile binance-live --yes` |
| Setelah deposit/penarikan manual | `taos baseline --profile binance-live --accept --yes` |
| Laporan | `taos report --profile binance-live` |
| Dashboard web hanya-baca | `taos dashboard --profile binance-live` (lihat di bawah) |
| Hentikan layanan | `sudo systemctl stop taos-run@binance-live` |

`kill` dan `panic` bekerja selagi layanan berjalan: panic diteruskan ke proses yang memegang profil.
Menghentikan layanan **tidak** menutup posisi; stop native di Binance tetap aktif. Stop yang
dikelola **stop guardian** (venue tanpa stop native: DEX, Indodax, Tokocrypto, sebagian paper)
**tidak aktif** selama TAOS mati: saat shutdown, `taos run` mendaftar posisi seperti itu dan
memperingatkan (juga lewat Telegram bila notifikasi aktif; pesan ditunggu ≤ 3 detik, bila belum
terkirim dikirim saat start berikutnya). Pesan "keep their protective stops" hanya muncul bila
semua posisi punya stop native. Opsi `shutdown.cancel_open_entries: true` (default `false`)
membatalkan order pembuka yang masih menunggu saat shutdown rapi; stop proteksi tidak pernah
dibatalkan.

Jika `taos status` menampilkan `reconciliation ...: mismatch`, order pembuka ditolak (R5) sampai
selisihnya selesai. Penyebab umum: deposit/penarikan di luar TAOS (selesaikan dengan
`taos baseline --accept --yes`), atau order/trade manual di pasangan yang di-trade TAOS.

### Daemon macet tetapi masih memegang lock profil (FR-CLI-03)

Gejala: `taos kill` mencetak `the running daemon did not confirm (...)`, `taos status` tanpa
`(via daemon)` tetapi `taos run: pid <n>`, dan (bila dipasang) monitor heartbeat membunyikan
alarm karena thread stop guardian tidak lagi menyelesaikan tick.

Yang sudah terjadi saat itu:

1. **Kill/panic sudah tercatat di `trades.db`** sebelum RPC dicoba. Status ini tidak bisa hilang
   dan berlaku untuk proses mana pun: setiap pemeriksaan risiko berikutnya menolak order pembuka
   (R1), dan monitor kill switch daemon membatalkan order pembuka begitu daemon responsif lagi.
2. **Tidak ada eksekusi langsung dari CLI** selama daemon memegang `run.lock`. `taos panic` hanya
   mengeksekusi sendiri bila lock bebas; bila tidak, ia melaporkan PID pemegang lock.
3. Stop native di venue (Binance, Hyperliquid) tetap melindungi posisi. Stop guardian (DEX,
   Indodax, Tokocrypto, sebagian paper) **tidak** bekerja selama daemon macet.

Risiko yang tersisa: order pembuka yang sudah menunggu di venue bisa terisi selama daemon macet,
dan stop proteksinya baru dipasang saat daemon (atau penggantinya) hidup lagi.

Tindakan:

```bash
sudo systemctl stop taos-run@binance-live        # SIGTERM; lewat 60 detik systemd mengirim SIGKILL
# atau langsung, bila sudah jelas macet:
sudo systemctl kill -s SIGKILL taos-run@binance-live
taos status --profile binance-live               # "taos run: not running" = lock sudah lepas
```

Lock profil adalah `flock`: OS melepaskannya begitu proses mati, tanpa berkas basi. Sesudah itu:

- `taos panic --profile <p> --yes` dieksekusi **langsung** dari CLI (menutup posisi, membatalkan
  order), atau
- `sudo systemctl start taos-run@<p>`: startup merekonsiliasi (fill yang terjadi diadopsi, stop
  proteksi dipasang ulang bila hilang), lalu monitor kill switch membaca kill dari DB dan
  membatalkan order pembuka. Kill tetap aktif sampai `taos resume`.

Bila Pi tidak bisa dijangkau sama sekali, batalkan order pembuka lewat aplikasi/web venue.

**Kenapa tidak ada `taos kill --force-direct`.** Membatalkan order di venue dari proses CLI
selagi daemon macet masih memegang lock tidak terbukti aman dengan dua proses:

- Daemon yang macet biasanya tertahan **di dalam** `oms.lock` (panggilan venue yang tidak
  kembali). `oms.lock` hanya berlaku di dalam satu proses, jadi CLI tidak bisa menunggu operasi
  yang sedang berjalan selesai: order berstatus `SUBMITTING` tidak diketahui nasibnya, dan
  daemon bisa melanjutkan pengiriman setelah CLI selesai membatalkan.
- Dua proses akan menulis transisi status order yang sama ke journal. Daemon yang bangun lagi
  bisa menimpa transisi dari CLI berdasarkan keadaan lama, atau CLI terhenti menunggu kunci
  tulis SQLite bila daemon macet di tengah transaksi.
- Hyperliquid menandatangani dengan nonce berbasis waktu per API wallet; dua proses yang memakai
  wallet yang sama bisa menghasilkan nonce bentrok, dan jadwal `scheduleCancel` (B40) dikelola
  oleh satu pemilik.
- Runtime live dari CLI harus dirakit di samping runtime daemon (rekonsiliasi, baseline, koneksi
  feed) tanpa lock yang menjamin satu pemilik; justru itu yang dicegah `run.lock` (B15).

Menghentikan daemon dulu (di atas) memberi hasil yang sama tanpa dua pemilik: OS melepas lock,
lalu jalur langsung yang sudah ada (`taos panic`) atau startup biasa yang menegakkan kill.

### Kill switch otomatis: rekonsiliasi dan jam (PRD 8.3 butir 4 dan 5)

Dua pemicu ini mengaktifkan kill switch mode `kill`. Artinya order pembuka ditolak (R1), order
pembuka yang masih terbuka dibatalkan, stop proteksi tetap aktif, dan penutupan posisi (agent,
guardian, operator, panic) tetap jalan. Notifikasi Telegram level `errors` mengirim
`🚨 Kill switch ON (kill, all venues) — trigger <pemicu>, by system`.

| Pemicu | Kapan | Ambang di `risk:` |
|---|---|---|
| `reconcile:unresolved` | Selisih rekonsiliasi non-dust masih teramati 5 menit setelah mismatch pertama. `ok` atau `dust_only` mereset hitungan. Dust tidak pernah memicu. Rekonsiliasi yang gagal (`error`) tidak membuka dan tidak menutup episode, tetapi episode yang sudah terbuka tetap dinilai: rentetan `error` tidak menahan kill. | `reconcile_kill_after_s: 300` |
| `clock_drift` | Jam Pi berbeda > 5 detik dari jam server venue pada 2 pengukuran beruntun. Pengukuran berjalan tiap 60 detik. Request jam berjalan di luar lock OMS dengan batas 3 detik, jadi endpoint yang macet tidak menahan stop guardian atau exit. Fetch yang gagal, lewat batas, atau terlalu lambat tidak dihitung. | `max_clock_drift_s: 5` |
| `risk_state:unreadable` | Saat start, state cooldown/pemutus sirkuit di `trades.db` tidak bisa dibaca. Isi rusak: hanya kunci yang rusak dihapus dan isinya dicatat di log (`dropped unreadable risk state <kunci>`), jadi setelah resume, restart berikutnya tidak mengunci lagi. Gagal baca (DB terkunci, tabel hilang): dicoba 3×, lalu kill tanpa menghapus apa pun (`could not be read`). | — |

Jam hanya diperiksa di venue yang punya jam server yang andal. Saat ini hanya Binance (live dan
shadow). Paper tidak diperiksa. Hyperliquid dan Solana juga tidak diperiksa, karena timestamp lain
tidak dipakai sebagai tebakan. Saat start, `taos run` menulis salah satu baris ini:
`Clock drift vs binance: checked every 60s, kill switch above 5s` atau
`Clock drift vs <venue>: not checked (venue has no server time)`. Untuk venue yang tidak diperiksa,
pastikan NTP sendiri (`timedatectl`).

Yang perlu dilakukan:

1. `taos status --profile <p>` dan `journalctl -u taos-run@<p> -n 200` untuk melihat penyebabnya.
   Untuk `clock_drift`, log berisi `system clock is <n>s off the <venue> clock`. Untuk
   `reconcile:unresolved`, log berisi `reconciliation mismatch on <venue> unresolved since <waktu>`.
2. Perbaiki penyebabnya. Untuk jam: `timedatectl`, tunggu `System clock synchronized: yes`, atau
   `sudo systemctl restart systemd-timesyncd`. Untuk selisih: lihat paragraf mismatch di atas.
3. `taos resume --profile <p> --yes`.

Setelah resume, pemicu tidak langsung menyala lagi. Rekonsiliasi menghitung ulang 5 menit dari
mismatch pertama yang teramati **sesudah** resume. Jam butuh 2 pengukuran buruk baru (± 2 menit).
Jadi, jika penyebabnya belum selesai, kill switch akan menyala lagi. Selama mismatch masih ada,
order pembuka tetap ditolak R5.

Episode mismatch tersimpan di `trades.db`, jadi restart tidak mereset 5 menitnya. Akibatnya,
mismatch yang belum selesai sejak **sebelum** restart (dan belum di-resume operator) bisa langsung
memicu kill switch pada mismatch pertama yang teramati setelah restart. Ini disengaja: restart
bukan cara untuk menunda pemicu.

Cooldown transient (60 detik) dan pemutus sirkuit (penolakan policy dalam 10 menit, error venue
beruntun) disimpan di `trades.db` (tabel `risk_state`). Restart tidak mengosongkannya. Cooldown
yang sudah lewat selama proses mati dibuang. Sisa cooldown juga tidak pernah lebih dari
`transient_cooldown_s`, meskipun jam Pi mundur setelah boot.

### Telegram dan notifikasi (F4)

```yaml
gateway:
  telegram:
    allowed_user_ids: [123456789]   # user ID Anda (@userinfobot)
    notify_level: trades            # all | trades | errors | none
    daily_summary_at: "07:00"       # jam WIB, ringkasan hari kemarin
agent:
  language: Indonesian              # bahasa balasan chat bebas
```

Token bot di `.env`: `TELEGRAM_BOT_TOKEN=...`. Tingkat notifikasi bertingkat:

| Level | Isi |
|---|---|
| `errors` | kill switch on/off, stop ditolak venue, guardian menutup/gagal, selisih rekonsiliasi, rekonsiliasi gagal 3× beruntun dan pulihnya, data venue basi > 10 menit, harga simbol basi > `marketdata.stale_alert_after_s` (default 120 s) dan pulihnya (sekali per episode per simbol), budget LLM habis |
| `trades` | `errors` + order terisi, ditolak risk/venue, ringkasan harian |
| `all` | `trades` + order terkirim, dibatalkan, kedaluwarsa |

Notifikasi dibaca dari journal oleh thread terpisah; Telegram yang tidak terjangkau hanya menunda
pesan (digabung dan dicoba lagi), tidak pernah menahan trading. Start pertama tidak mengirim
riwayat lama. Setiap perintah operator tercatat di `logs/taos.log` sebagai
`gateway: /status from operator ...` (tanpa isi pesan).

### Dead-man heartbeat ke monitor eksternal (FR-SCH-06)

Stop guardian mati bersama TAOS; Telegram dari TAOS juga ikut mati. Karena itu TAOS bisa mem-ping
sebuah URL di luar Pi, dan **monitor di sana** yang memberi tahu Anda saat ping berhenti. Fitur
ini berbeda dari dead-man switch Hyperliquid (`scheduleCancel`, B40) di bawah.

1. Buat check gratis di layanan monitor bergaya *healthchecks* (mis. akun gratis healthchecks.io,
   atau instans [Healthchecks](https://github.com/healthchecks/healthchecks) open-source yang Anda
   jalankan sendiri **di luar Pi**, mis. di VPS yang sudah ada). Tidak perlu layanan berbayar;
   monitor apa pun yang menerima HTTP GET ke URL unik dan memberi alarm bila ping tidak datang
   sudah cukup. Atur *period* = interval TAOS (60 s) dan *grace* mis. 3–5 menit, lalu sambungkan
   notifikasinya ke email/Telegram Anda (di sisi monitor, bukan bot TAOS).
2. URL ping memuat token: simpan di `.env` profil (izin 600), bukan di `config.yaml`:

   ```bash
   sudo -u taos nano /var/lib/taos/profiles/binance-live/.env
   #   HEARTBEAT_URL=https://hc-ping.com/<uuid-anda>
   ```

   `heartbeat.url` di config tetap didukung, tetapi `HEARTBEAT_URL` di `.env` menang. Hanya
   `https://`. Log hanya menyebut host-nya, tidak pernah URL lengkap.
3. Opsional di `config.yaml`:

   ```yaml
   heartbeat:
     interval_s: 60   # 30..3600
     timeout_s: 10    # 1..25, batas waktu satu ping
   ```

4. Restart layanan; saat start tercetak `Dead-man heartbeat on: <host> every 60 s`.

TAOS hanya mem-ping selama loop trading **sehat**: feed harga tidak basi, thread stop guardian
menyelesaikan tick dalam 15 detik terakhir, dan rekonsiliasi terakhir bukan `error`/`mismatch`
serta tidak lebih tua dari 180 detik (tenggat sama setelah start). Bila tidak sehat, ping berhenti
dengan sengaja sehingga monitor membunyikan alarm, dan `logs/errors.log` mencatat alasannya
sekali (`dead-man heartbeat ... paused ...: <alasan>`). Ping yang gagal (jaringan, HTTP ≥ 400)
dicatat sekali per episode dan tidak pernah menghambat trading.

Shutdown yang disengaja (`systemctl stop`, upgrade) juga menghentikan ping: jeda (*pause*) check
di monitor dulu, atau abaikan satu alarm. Di mode `shadow`/`live_micro` tanpa URL, `taos run`
mencetak `Dead-man heartbeat off: set HEARTBEAT_URL ...`.

### Scheduler, laporan, dan mode monitor (F4)

```yaml
scheduler:
  timezone: Asia/Jakarta          # zona waktu cron job
  weekly_report: "0 8 * * 1"      # evaluasi mingguan (Senin 08:00); null = mati
  monitors:
    - name: btc-watch
      every: 5m                   # durasi: 5m, 1h, ...
      symbols: [BTC/USDT]         # harus ada di risk.allowlist
      move_pct: 2                 # bangunkan agent bila harga bergerak ≥ 2% sejak bangun terakhir
```

- Laporan harian (`gateway.telegram.daily_summary_at`, WIB) dan evaluasi mingguan dikirim lewat
  Telegram bila `notify_level` minimal `trades`.
- Monitor tidak memakai LLM: harga dari feed lokal di-hash; agent chat Telegram dibangunkan hanya
  bila pergerakan melewati ambang, dengan diff di prompt (budget LLM tetap dicek).
- Setiap run (job dan strategi) tercatat di ledger `state.db`; slot yang sama tidak pernah jalan
  dua kali, juga setelah restart. Slot yang terlewat saat daemon mati dijalankan sekali bila
  terlambat ≤ setengah periode (maks 2 jam), selain itu dicatat `missed`.

```bash
taos jobs --profile binance-live      # jadwal, run terakhir, "duplicate slots: 0"
```

#### Pemicu monitor selain harga (FR-SCH-03)

Semua pemicu deterministik (tanpa LLM), angka `Decimal`, opsional; minimal satu aktif per
monitor. `move_pct: null` mematikan pemicu harga.

```yaml
scheduler:
  monitors:
    - name: hl-risk
      every: 5m
      symbols: [BTC/USDC]
      move_pct: null              # matikan pemicu harga
      funding_abs_gte: 0.01       # perps saja: |funding per jam| ≥ 0.01 %/jam
      balance_drop_pct: 10        # saldo bebas mata uang dasar turun ≥ 10% sejak bangun terakhir
      position_pnl_pct_lte: -3    # PnL belum terealisasi posisi ≤ -3% dari harga masuk
      position_pnl_pct_gte: 8     # ... atau ≥ +8%
      spread_pct_gte: 0.5         # spread bid/ask ≥ 0.5% dari mid
      cooldown: 30m               # jeda minimum antar bangun (opsional)
```

| Pemicu | Jenis | Menyala bila | Dedupe |
|---|---|---|---|
| `move_pct` | relatif baseline | harga mid bergerak ≥ X% dari harga saat bangun terakhir | baseline maju setelah bangun |
| `balance_drop_pct` | relatif baseline | saldo bebas `base_currency` turun ≥ X% dari saldo saat bangun terakhir | baseline maju setelah bangun |
| `funding_abs_gte` | level | \|rate funding per jam\| (dalam %) ≥ X | menyala sekali; dipersenjatai lagi setelah kembali di bawah X |
| `position_pnl_pct_lte` / `_gte` | level | PnL posisi terbuka (rata-rata harga masuk vs mid) ≤ / ≥ X% | sama |
| `spread_pct_gte` | level | (ask − bid) / mid ≥ X% | sama |

- `funding_abs_gte` di profil yang venue-nya spot = **error config** (`taos doctor` menolak).
- Agent sibuk atau masih `cooldown`: pemicu tidak hangus; dicoba lagi pada run berikutnya.
- Prompt menyebut pemicu yang menyala beserta angkanya, posisi terbuka, dan sumbernya (jadwal
  atau webhook); tidak pernah berisi rahasia.
- **Event on-chain tidak didukung** (FR-SCH-03 menyebutnya): belum ada sumber data murah yang
  bisa dibaca tanpa LLM. Gunakan webhook (di bawah) dari layanan pemantau on-chain pihak ketiga.

### Webhook masuk (FR-GW-06, B54)

Mati secara default. Webhook **hanya** bisa: (1) membangunkan agent untuk satu giliran
hanya-baca, (2) mengevaluasi segera monitor yang dikonfigurasi, (3) membuat run baru pipeline
terjadwal. Payload adalah data untuk agent, bukan perintah.

**Yang tidak bisa dilakukan webhook** (dijamin kode dan test, bukan hanya prompt):
- membuat, mengubah, atau membatalkan order; giliran yang dibangunkan webhook memakai agent
  terpisah dengan toolset `market`/`account`/`journal` saja (tanpa `trade`, `memory`, `skill`,
  `delegate`), walau chat operator punya `trade`;
- mengubah config, batas risiko, allowlist, kunci, atau kill switch (`/kill`, `/resume`, dsb.
  tetap hanya lewat Telegram/CLI);
- menulis memori atau skill agent, atau melanjutkan sesi chat operator;
- memicu monitor/pipeline yang tidak ada di config;
- memajukan state monitor: evaluasi monitor lewat webhook hanya **melapor** (giliran terbatas);
  baseline, pemicu yang sudah menyala, dan cooldown tetap milik run terjadwal, yang membangunkan
  agent penuh. Pemegang rahasia tidak bisa "menghabiskan" sebuah crossing lebih dulu;
- melewati budget LLM harian, sub-budget harian webhook (`max_wakes_per_day`,
  `max_pipeline_runs_per_day`), atau antrian agent: giliran webhook punya jalur sendiri satu
  slot, berprioritas rendah, dan ditolak (HTTP 503) bila operator punya pesan yang menunggu;
  budget diperiksa lagi saat giliran benar-benar mulai;
- membuat lebih dari satu run aktif per pipeline (HTTP 409 sampai run sebelumnya selesai).

Order tetap hanya lahir dari usulan agent di giliran biasa, lewat RiskEngine → OMS.

```yaml
webhook:
  enabled: true
  bind: 127.0.0.1                 # default; selain loopback hanya IP Tailscale (100.64.0.0/10)
  port: 8788
  allowed_hosts: []               # nama MagicDNS Tailscale bila diakses lewat nama
  max_body_bytes: 2048
  replay_window_s: 300            # selisih timestamp maksimum
  per_source_per_minute: 10       # SEMUA permintaan per alamat, termasuk yang ditolak
  global_per_minute: 6            # hanya permintaan yang lolos HMAC, dari semua sumber
  max_wakes_per_day: 10           # giliran agent (wake + monitor yang menyala) per hari UTC
  max_pipeline_runs_per_day: 4
```

Rahasia di `.env` profil (izin 600), minimal 32 karakter dan minimal 10 karakter berbeda
(`taos doctor` dan `taos run` menolak rahasia lemah); tanpa rahasia yang sah webhook tetap mati
dan `taos run` memberi tahu:

```bash
openssl rand -hex 32            # salin hasilnya; ketik langsung di Pi
sudo -u taos nano /var/lib/taos/profiles/<profil>/.env
#   WEBHOOK_SECRET=<64 karakter hex>
sudo -u taos chmod 600 /var/lib/taos/profiles/<profil>/.env
```

Protokol: `POST /webhook`, `Content-Type: application/json`, header
`X-Taos-Timestamp: <detik epoch>` dan
`X-Taos-Signature: sha256=<hex HMAC-SHA256(WEBHOOK_SECRET, "<timestamp>." + body mentah)>`.
Body JSON ketat: `{"action": "wake", "note": "..."}` (note opsional, ≤ 280 karakter),
`{"action": "monitor", "target": "<nama monitor>"}`, atau
`{"action": "pipeline", "target": "<nama pipeline terjadwal>"}`. Field lain ditolak.

```bash
SECRET='...isi WEBHOOK_SECRET...'
BODY='{"action":"wake","note":"TradingView: BTC menembus 100k"}'
TS=$(date +%s)
SIG=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$SECRET" -hex | sed 's/^.* //')
curl -sS -X POST http://127.0.0.1:8788/webhook \
  -H 'Content-Type: application/json' \
  -H "X-Taos-Timestamp: $TS" \
  -H "X-Taos-Signature: sha256=$SIG" \
  --data-binary "$BODY"
# 202 {"status": "accepted", ...}; 401 = tanda tangan/timestamp salah atau replay;
# 429 = batas laju atau sub-budget harian habis; 409 = run pipeline webhook masih berjalan;
# 413 = body terlalu besar; 503 = agent sibuk / tidak dibangunkan (coba lagi nanti)
```

- Timestamp di luar ±`replay_window_s` ditolak; satu tanda tangan hanya diterima sekali (kirim
  ulang = timestamp baru).
- `note` diperlakukan sebagai teks **tidak tepercaya**: disaring ke ASCII polos (tanpa `<>[]`,
  backtick, baris baru, atau karakter kontrol) lalu dipagari di prompt dengan peringatan agar
  agent tidak mengikuti instruksi di dalamnya. Kode tidak pernah menafsirkannya.
- Setiap permintaan dicatat di `logs/` (diterima/ditolak + alasan + alamat sumber), tanpa
  rahasia, body, atau note.
- `note` juga dibersihkan dari tautan (`http://…`, `www.…`) sebelum sampai ke agent.
- Pengirim di luar Pi (mis. TradingView) tidak bisa menjangkau loopback: pasang relay milik
  Anda di dalam tailnet, atau bind ke IP Tailscale Pi. Jangan pernah membuka port ini ke internet.

**Ketahanan dan sisa risiko DoS.** Server memutus koneksi yang melewati tenggat total 15 detik
(termasuk klien yang meneteskan header pelan-pelan), membatasi 8 koneksi serentak dan 2 per
alamat sumber, dan menghitung batas global hanya untuk permintaan yang lolos HMAC, sehingga
sampah tanpa rahasia dari satu alamat tidak menutup webhook bagi pengirim sah. Sisa risiko yang
diterima: siapa pun yang bisa menjangkau port (mesin ini atau anggota tailnet) tetap bisa
menghabiskan kuota per-sumber miliknya sendiri dan memakai 2 slot koneksi; pengirim sah dari
alamat yang sama ikut terkena. Mitigasinya jaringan: bind loopback (default) atau batasi ACL
Tailscale ke relay Anda saja. Dashboard memakai penjaga yang sama (tenggat 30 detik, 8 koneksi
per alamat).

### Memori agent (F5)

- Agent menyimpan pelajaran di "catatan agent" (maks 2000 karakter) lewat toolset `memory`
  (default aktif di chat Telegram). Catatan masuk ke prompt sesi berikutnya, beku sejak awal sesi.
- "Profil operator" (preferensi Anda) hanya berubah bila Anda menerima usulan agent:
  `/memory` (lihat), `/memory accept <id>`, `/memory reject <id>`, `/memory forget <teks>`;
  di Pi juga `taos memory --profile <p> [accept <id>]`.
- Saat Anda menyebut simbol yang di-trade (mis. "BTC"), ringkasan 5 trade terakhir simbol itu dari
  journal ikut dikirim ke agent sebagai blok berpagar. Bila candle 1h tersedia (cache
  `market.duckdb` milik runtime), blok itu juga memuat maksimal 3 trade lampau yang masuk pada
  **kondisi pasar serupa** beserta hasilnya (PnL, keluar karena stop-loss/take-profit/close).
  "Serupa" dihitung kode, bukan LLM: arah tren (EMA20 vs EMA50), bucket RSI14, persentil
  volatilitas ATR14, dan posisi harga di rentang 50 candle, semuanya dari candle yang sudah tutup
  sebelum entry (tanpa lookahead). Ini konteks historis, bukan sinyal. Tanpa candle di cache
  (mis. `taos chat` tanpa toolset trading, atau cache dipegang daemon) bagian ini dilewati.
- Blok yang sama tidak dikirim ulang dalam satu sesi selama isinya tidak berubah; setelah kompresi
  konteks atau `/new` dikirim lagi. Sesi `research` tidak pernah mendapat memori.
- Tiap 10 giliran chat (`memory.review_every`, 0 = mati), review latar belakang dengan model aux
  meninjau trade yang selesai sejak review terakhir lalu menyimpan pelajaran / draft strategi.
  Tanpa trade baru tidak ada panggilan LLM; budget harian tetap dicek; review tidak bisa trading.

### Kanal riset browser (R2, B65)

Kanal `browser` membaca halaman ber-JavaScript di host yang Anda izinkan, hanya-baca: agent
melihat teks terlihat + tabel tautan bernomor dan hanya bisa `open`, `scroll`, `follow <nomor>`
(maks 6 langkah per panggilan). Tidak ada mengetik, form, login, cookie, unggah, atau unduh;
request selain GET/HEAD dari halaman diblokir. Mati secara default.

```bash
sudo apt install -y chromium          # Raspberry Pi OS / Debian: biner di /usr/bin/chromium
```

Di `config.yaml` profil (operator saja; agent tidak bisa mengubahnya):

```yaml
research:
  browser:
    enabled: true
    hosts: [www.binance.com, "*.tokenunlocks.app"]   # persis, atau *.domain = subdomain saja
    chromium_path: /usr/bin/chromium   # null = cari chromium / chromium-browser / google-chrome
    action_timeout_s: 20               # 5..60
    session_timeout_s: 90              # 10..300
    max_text_chars: 20000              # 2000..100000, dibagi rata antarlangkah
```

Lalu `taos doctor --profile <p>`: baris `research_browser` menyebut `disabled`, `enabled but
chromium not found` (pasang paket atau isi `chromium_path`), `host allowlist is empty`, atau `ok`
dengan path biner dan jumlah host. Baris `research` menandai kanal `browser` `needs_setup` bila
biner tidak ada. Doctor tidak menyalakan browser; uji pertama lewat chat dengan toolset
`research`.

Perilaku di Pi: satu browser per proses `taos` (panggilan kedua yang bersamaan = `busy`), profil
sementara baru di `/tmp` per sesi lalu dihapus, prioritas `nice 10`, dan seluruh grup proses
Chromium dibunuh di akhir sesi atau saat tenggat. CDP lewat pipe, tidak ada port debug. Satu sesi
memakai beberapa ratus MB RAM selama beberapa detik; jangan menyalakannya di Pi 2 GB yang sudah
sesak. Chromium berjalan di dalam unit `taos-run@` (NoNewPrivileges, ProtectSystem=strict,
PrivateTmp); sandbox Chromium memakai user namespace, jadi unit tidak boleh diberi
`RestrictNamespaces=`. Bila `taos` berjalan sebagai root (mis. kontainer), `--no-sandbox`
dipakai dan dicatat di log.

Semua lalu lintas Chromium (http, https, WebSocket, juga ke `127.0.0.1`) lewat proxy egress
kecil di dalam proses `taos` (127.0.0.1, port acak per sesi, ditutup di akhir sesi). Proxy yang
me-resolve DNS dan menolak alamat privat/Tailscale/loopback/metadata serta port selain 80/443;
Chromium sendiri tidak me-resolve nama tujuan. Halaman yang mencoba membuka WebSocket atau gambar
ke router, Pi, atau tailnet ditolak di sana. Gladi Linux (`deploy/rehearsal/run.sh`, fase
`browser`) menjalankan satu sesi di sandbox yang disalin dari unit ini.

### Strategi buatan agent (F5)

Agent bisa membuat draft strategi (`skill_draft`) tetapi tidak pernah mengaktifkannya. Tinjau dan
aktifkan dengan:

```bash
taos skill activate <nama> --profile <p>   # menampilkan isi persis + uji jadwal/override/allowlist
```

Strategi buatan agent hanya berjalan di profil `paper`, dan hanya versi yang persis Anda aktifkan
(hash file dicatat; tambalan sesudahnya tidak ikut berjalan sampai diaktifkan ulang).

### Kurator strategi (F5)

Tiap Senin 08:30 WIB (`scheduler.curator`), kurator menilai strategi `active`/`watch` yang punya
>= 30 hari riwayat dan >= 20 trade selesai (50 trade terakhir; expectancy setelah biaya LLM, drawdown
kurva PnL <= 10% modal):

- `active → watch` bila buruk (watch = hanya menutup posisi, tidak membuka baru);
- `watch → archived` bila masih buruk minggu berikutnya; `watch → active` bila bagus dua kali;
- `pinned: true` di frontmatter = tidak pernah diubah; `draft` dan `archived` tidak disentuh.

Perubahan berlaku langsung di `taos run`, folder skill di-backup ke `skills/.backup/`, dan laporan
dikirim ke Telegram.

### Sub-agent analis (F5)

Agent chat Telegram dan `taos chat` (`--toolsets market,delegate`, perlu mode `paper` karena
menyalakan runtime) bisa memanggil `delegate` ke analis spesialis: `technical_scanner` (data pasar),
`macro_news` dan `sentiment` (riset publik). Analis mengembalikan `AnalystBrief` (bias, skor,
keyakinan, ringkasan, red flags), tidak bisa trading/menulis memori/mendelegasikan lagi, maksimal
4 sekaligus, dan analis riset hanya menerima tujuan (bukan saldo/posisi Anda). Biaya LLM analis
masuk ke sesi chat yang memanggilnya. Role `whale_onchain` belum ada (belum ada sumber data
on-chain; B31).

### Data pasar lewat WebSocket (B51, FR-MD-01/05)

Bawaan tetap **REST** (polling `marketdata.poll_interval_s`, guardian tiap 1 s). Stream WebSocket
publik (gratis, tanpa kunci) bisa diaktifkan per profil untuk Binance spot dan Hyperliquid:

```yaml
marketdata:
  transport: websocket        # rest (bawaan) | websocket
  stream_stale_after_s: 5     # quote stream lebih tua dari ini -> simbol itu kembali ke REST
  stream_urls: {}             # opsional, per bursa: {binance: wss://..., hyperliquid: wss://...}
```

- URL bawaan: Binance `wss://data-stream.binance.vision` (endpoint khusus data pasar; nama
  `stream.binance.com` terkena pembajakan DNS ISP, sertifikatnya tidak cocok), Binance testnet
  `wss://stream.testnet.binance.vision`, Hyperliquid `wss://api.hyperliquid.xyz/ws`, testnet
  `wss://api.hyperliquid-testnet.xyz/ws`.
- Jaringan stream **mengikuti base URL sumber REST yang dipakai profil**, bukan flag terpisah:
  REST `testnet.binance.vision` -> stream testnet, REST `data-api.binance.vision` /
  `api.binance.com` -> stream mainnet (paper selalu membaca mainnet), Hyperliquid sama. Dengan
  begitu fallback REST tidak pernah berpindah ke pasar lain. REST mirror (`marketdata.base_url` /
  `venues.<nama>.base_url` lain) tidak bisa dipastikan jaringannya: tetap REST, kecuali
  `stream_urls.<bursa>` diisi (operator menjamin URL itu satu pasar dengan mirror REST-nya).
- Bursa lain (Bybit, OKX, Indodax, Tokocrypto, DEX), dua simbol allowlist yang jatuh ke kunci
  stream yang sama (mis. `BTC/USDT` dan `btc/usdt`), atau REST tak dikenal tetap REST; log
  mencatat `no websocket stream for '<bursa>' ...; using REST` atau alasan lainnya.
- **Timestamp masa depan ditolak.** Pesan yang waktunya lebih dari 2 s di depan jam lokal dianggap
  rusak dan tidak menggeser jam/urutan stream; quote berumur negatif di luar toleransi tidak
  pernah dianggap segar maupun dipilih di atas REST. Jaga NTP Pi tetap sinkron: jam lokal yang
  tertinggal > 2 s membuat stream ditolak dan TAOS diam-diam berjalan di REST (fail-closed).
- Agent/risk dan stop guardian punya **koneksi stream sendiri-sendiri** (FR-MD-05): satu koneksi
  macet tidak membutakan keduanya.
- **Fail-closed.** Per simbol, stream dipakai hanya bila terhubung dan quote-nya berumur (dari
  timestamp bursa) <= `stream_stale_after_s`; selain itu simbol itu otomatis di-poll lewat REST dan
  kembali ke stream begitu stream segar lagi. Quote stream dari koneksi putus tidak pernah dipakai,
  dan umur selalu dihitung dari timestamp bursa, jadi data basi tetap ditolak Risk Engine.
  Binance `bookTicker` tidak membawa timestamp; umurnya diambil dari `E` stream `@ticker` terakhir
  (~1 s), bukan dari waktu tiba.
- Koneksi diulang otomatis (backoff eksponensial 0.5 s..30 s ber-jitter) bila server menutup,
  ping/pong gagal, handshake > 15 s, 30 s tanpa pesan, pesan > 64 KiB, atau umur koneksi 23.5 jam
  (bursa memutus di 24 jam). Gagal konek/putus dicatat WARNING pada kegagalan pertama dan tiap
  kelipatan 10. Pesan rusak (termasuk JSON bersarang sangat dalam) dilewati, peringatan sekali per
  koneksi. Quote stream dibuang saat koneksi putus.
- Config ditolak saat dimuat (`taos run`, `taos doctor`) kecuali
  `stream_stale_after_s + poll_interval_s + 2 < risk.max_price_age_s` dan
  `stream_stale_after_s + 1 + 2 < risk.stop_attach_timeout_s` (1 s = poll guardian, 2 s = margin
  latensi REST): REST harus sudah menyajikan harga segar sebelum harga dianggap basi.
- Peralihan dicatat sekali per episode: `agent feed BTC/USDT: market data transport websocket ->
  rest (stream stale or down)` lalu `... rest -> websocket`. Status saat ini:

```bash
sudo -u taos /opt/taos/.venv/bin/taos status -p <profil>
# market data: agent=websocket guardian=websocket
#   lainnya: "rest (stream down)", "rest (stream stale: BTC/USDT)", "websocket; rest for ETH/USDT"
```

Baris itu hanya muncul saat `taos run` hidup (lewat daemon). Cek jalur jaringan sebelum
mengaktifkan: `curl -sI https://data-stream.binance.vision` harus berhasil dari Pi.

### Kompresi konteks (F5)

Chat panjang tetap muat: saat riwayat sesi mencapai 50% `llm.context_window` (default 200000),
pesan lama diringkas model aux `llm.aux.compress`. Posisi, order aktif, dan PnL **tidak**
diringkas LLM; blok itu dibuat kode dari OMS dan disisipkan apa adanya. Pesan lama tetap tersimpan
di `state.db` (ditandai `compacted`) untuk audit.

### Paper perps Hyperliquid (F6)

Perps hanya **paper** (B33): leverage, short, funding per jam, dan likuidasi disimulasikan dengan
data publik Hyperliquid (tanpa kunci, tanpa koneksi trading). Profil terpisah, misalnya
`hl-perps-paper`:

```bash
sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos init hl-perps-paper
```

`/var/lib/taos/profiles/hl-perps-paper/config.yaml`:

```yaml
base_currency: USDC
equity_allocation: 1000
venues:
  paper: {type: paper, exchange: hyperliquid, market: perp}
risk:
  allowlist:
    paper: ["BTC/USDC:USDC", "ETH/USDC:USDC"]
  max_leverage: 3                 # B35, isolated; strategi hanya boleh memperketat
  max_gross_exposure_perp_pct: 100  # R10: notional bruto <= 100% ekuitas
  liquidation_atr_mult: 3         # R12: likuidasi >= 3x ATR harian dari entry
```

- Simbol gaya CCXT `BASE/USDC:USDC`. Aturan pasar (lot, tick, leverage maks, maintenance margin)
  diambil dari metadata Hyperliquid.
- Strategi boleh short dengan `sides: short` atau `sides: both` dan `leverage: 2` di SKILL.md.
  Di venue spot, short selalu diabaikan.
- Agent: tool `get_funding`, dan `propose_order` menerima `leverage`. Risk Engine (R11) yang
  memutuskan.
- Stop wajib berada di antara entry dan harga likuidasi (R12). Bila harga melompat melewati
  keduanya, simulasi melikuidasi posisi dan rugi dibatasi sebesar margin.
- `taos backtest` pada profil ini memakai venue perps. Funding historis belum disimulasikan
  (dihitung 0, tercatat di catatan hasil).
- Jalankan sebagai layanan terpisah: `sudo systemctl start taos-run@hl-perps-paper`.

### Paper dan shadow di Bybit / OKX spot (B50)

Bybit dan OKX (pasangan USDT) baru tersedia sebagai **data publik**: harga, order book, candle,
dan aturan pasar (tick, lot, qty minimum, notional minimum) dari REST publik tanpa kunci. Adapter
order live belum ada sampai operator punya akun dan kunci API, jadi profil `live_micro` di bursa
ini ditolak saat start ("adapter live belum ada; butuh akun & kunci API"). Tidak ada layanan
berbayar yang dibutuhkan.

Profil paper, misalnya `bybit-paper` (untuk OKX cukup ganti `exchange: okx`, profil `okx-paper`):

```bash
sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos init bybit-paper
```

`/var/lib/taos/profiles/bybit-paper/config.yaml`:

```yaml
base_currency: USDT
equity_allocation: 1000
venues:
  paper: {type: paper, exchange: bybit}   # atau exchange: okx
risk:
  allowlist:
    paper: ["BTC/USDT", "ETH/USDT"]
```

- Harga, candle `taos backtest`, dan stop native paper mengikuti bursa yang dipilih. Bybit dan
  OKX punya stop native di spot, jadi paper meniru stop native (guardian tetap cadangan).
- Shadow tanpa akun: `mode: shadow` dengan `venues: {bybit: {type: ccxt, exchange: bybit}}`
  memakai harga publik bursa itu dan saldo simulasi `equity_allocation`. Order tidak pernah
  dikirim dan tidak pernah terisi (status `EXPIRED`), jadi yang diuji keputusan strategi dan Risk
  Engine terhadap pasar nyata, bukan akun. Tidak perlu kunci di `.env`.
- Cek konektivitas dan simbol allowlist: `taos doctor --profile bybit-paper --live` (cek
  `paper:public (bybit)` gagal jika endpoint tak terjangkau atau simbol tidak ada di bursa).
- OKX tidak menerbitkan notional minimum spot; TAOS memakai 0 dan qty minimum (`minSz`)
  sebagai batas.
- Batas laju dijaga di klien: Bybit maks 10 permintaan/detik (batas resmi 600 per 5 detik per IP),
  OKX maks 5/detik (batas resmi data publik 20 per 2 detik). 429/5xx diulang otomatis.
- **Akses dari Indonesia:** `api.bybit.com` dan `www.okx.com` bisa diblokir DNS oleh ISP (resolve
  ke `::1`), sama seperti `api.binance.com` (bagian 2). Bybit juga membalas 403 bila IP terkena ban
  karena terlalu sering (tunggu >= 10 menit). TAOS **tidak** mengakali blokir: error 403/451
  dilaporkan apa adanya, jalur jaringan dan kepatuhan regulasi tanggung jawab operator (B19).
  Periksa dulu:

```bash
getent hosts api.bybit.com www.okx.com   # harus alamat publik, bukan ::1 / 0.0.0.0
curl -s -m 5 'https://api.bybit.com/v5/market/time'
curl -s -m 5 'https://www.okx.com/api/v5/public/time'
```

  Mirror resmi bisa dipasang lewat `base_url` venue (mis. `base_url: https://api.bytick.com`).

### Paper/shadow rupiah: Indodax dan Tokocrypto (B50)

Data pasar **publik** dua bursa Indonesia (tanpa kunci, tanpa biaya), mata uang dasar **IDR**.
Belum ada adapter order live: `live_micro`/`live` ditolak sampai operator punya akun dan kunci API.
Ini bursa Indonesia: jalur jaringan dan kepatuhan regulasi tanggung jawab operator; TAOS hanya
menyediakan `venues.<nama>.base_url` dan cek konektivitas.

```bash
sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos init indodax-idr
```

`/var/lib/taos/profiles/indodax-idr/config.yaml`:

```yaml
mode: paper
base_currency: IDR              # wajib: pasangan ber-quote IDR
equity_allocation: 100000000    # dalam IDR; default 300 hanya masuk akal untuk USDT
venues:
  indodax: {type: paper, exchange: indodax}    # atau tokocrypto: {type: paper, exchange: tokocrypto}
risk:
  allowlist:
    indodax: [BTC/IDR]          # Indodax: satu simbol (batas 180 permintaan/menit per IP)
  max_price_age_s: 35           # Indodax: ticker/depth lewat cache CDN hingga 30 s
  stop_attach_timeout_s: 35     # guardian menutup posisi bila feed lebih tua dari ini
```

Override yang wajib untuk IDR (validasi config menolak profil tanpa ini):

- `equity_allocation` dalam rupiah. Order terbesar `equity_allocation x max_order_pct` harus
  >= minimum bursa (Indodax 10.000 IDR, Tokocrypto 20.000 IDR untuk BTC/IDR). Indodax tidak punya
  stop native lewat API, jadi Risk Engine (R8) membatasi order ke **1% ekuitas**: untuk BTC/IDR
  butuh ekuitas >= 1.000.000 IDR; 100.000.000 memberi ruang.
- Indodax: `max_price_age_s >= 34` dan `stop_attach_timeout_s >= 33`. Tokocrypto tidak di-cache,
  default (10 s) cukup.
- Indodax: satu simbol per profil pada poll default (feed harga + feed guardian 1 s = 90
  permintaan/menit; batas yang dipakai TAOS 120 dari 180).

Yang tidak dipakai di IDR (dalam USD, tidak ikut terkonversi):

- `risk.max_micro_order_usd` (plafon live_micro dalam USD) tidak dipakai untuk mata uang dasar
  non-USD. Untuk live_micro IDR wajib `risk.max_micro_order_quote` (plafon dalam rupiah, minimal
  1,25 × min_notional venue); tanpa itu config ditolak dan R8 menolak setiap order (fail-closed).
- Mode `live` IDR wajib `llm.live_budget_usd` (anggaran LLM harian eksplisit dalam USD): rasio
  ekuitas tidak bisa dikonversi tanpa kurs. Tanpa nilai itu anggaran = 0.
- `llm.research_budget_usd` dan biaya LLM tetap dalam USD (dibandingkan dengan biaya USD, benar).

Detail per bursa:

- **Indodax**: simbol `BTC/IDR` (API `btcidr`), fee paper 0,2% (taker dari `/api/pairs`), stop
  lewat stop guardian. Candle dari `/tradingview/history_v2` (1m/5m/15m/1h/4h/1d); riwayat 1 menit
  hanya ~9 hari, jam/hari lebih dari setahun.
- **Tokocrypto**: hanya pasangan **IDR** MAIN (type 1, mis. `BTC/IDR`, `ETH/IDR`; tidak ada lagi
  IDRT). Data dari `www.tokocrypto.site/api/v3` (gaya Binance), aturan dari
  `www.tokocrypto.com/open/v1/common/symbols`. Pasangan NEXT (type 3, mis. `GOAT/IDR`) ditolak.
  Punya stop native (STOP_LOSS_LIMIT), jadi paper menirunya. Fee tidak ada di API publik: paper
  memakai 0,2% (konservatif). Riwayat BTC/IDR mulai 2025-11-29; candle pertama berisi lonjakan
  peluncuran.
- `taos backtest` dan `taos report` (baseline) memakai sumber bursa yang sama.
- **Shadow tanpa akun**: sama seperti Bybit/OKX di atas (`{type: ccxt, exchange: indodax}`,
  `mode: shadow`); fee simulasi mengikuti bursa (0,2%). `live_micro` ditolak saat start dan
  ditandai gagal oleh `taos doctor` ("adapter live belum ada").
- Cek konektivitas: `taos doctor --profile indodax-idr --live` (cek `indodax:public (indodax)`:
  quote, tick, lot, dan minimum order per simbol allowlist).
- `marketdata.base_url` adalah mirror Binance dan tidak dipakai untuk bursa lain; mirror bursa
  diatur lewat `venues.<nama>.base_url`.
- Batas laju dijaga di klien: Indodax maks 3 permintaan/detik (batas resmi 180/menit per IP).
- Telegram, ringkasan harian, dan dashboard menampilkan IDR bulat dengan pemisah ribuan
  (`100,250,001 IDR`).

### Paper DEX Solana lewat Jupiter (F7)

Swap token spot di Solana hanya **paper** sampai venue live F7-3 (B41/B42). Harga eksekusi diambil
dari quote Jupiter yang nyata (`https://lite-api.jup.ag/swap/v1/quote`, publik, tanpa kunci),
candle untuk strategi/ATR dari pasar acuan Binance publik. Profil terpisah, misalnya `jup-paper`:

```bash
sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos init jup-paper
```

`/var/lib/taos/profiles/jup-paper/config.yaml`:

```yaml
base_currency: USDC               # = token quote (pasangan X/SOL tidak didukung)
equity_allocation: 1000
venues:
  jup:
    type: paper
    chain: solana                 # penanda venue DEX; bagi Risk Engine tetap spot (long saja)
    slippage_bps: 50              # batas price impact swap pembuka (<= emergency_slippage_pct)
    quote_notional: 500           # ukuran acuan bid/ask = kedalaman book R13, dalam USDC
    quote_ttl_s: 10               # cache quote; >= 10 agar muat budget laju API gratis
    priority_fee_lamports: 50000  # + 5000 lamport fee dasar per swap
    tokens:
      SOL:  {mint: So11111111111111111111111111111111111111112, decimals: 9, reference: SOL/USDT}
      USDC: {mint: EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v, decimals: 6}
risk:
  max_price_age_s: 15             # >= quote_ttl_s + marketdata.poll_interval_s + 2
  stop_attach_timeout_s: 15       # >= quote_ttl_s + 1 + 2 (feed guardian)
  allowlist:
    jup: [SOL/USDC]               # satu simbol per venue Jupiter (budget laju)
```

- **Stop di DEX hanya dijaga stop guardian dan hanya bekerja selama Pi (layanan `taos run`)
  hidup.** DEX tidak punya stop native: bila Pi mati, listrik padam, atau jaringan putus, tidak
  ada yang menutup posisi. Karena itu R8 membatasi order ke 1% ekuitas.
- **Budget laju.** API quote Jupiter gratis ~5 permintaan per 10 detik. TAOS membaginya: 3 untuk
  feed harga + feed guardian (quote di-cache `quote_ttl_s`, 2 permintaan per pembaruan) dan 2
  untuk order (quote fill). Jalur order tidak pernah menunggu: bila habis, order ditahan
  (`VenueBackoffError`, tidak ada swap) dan dicoba lagi nanti, sehingga feed guardian tidak
  pernah kelaparan. `taos doctor`/loader menolak config yang tidak muat (lebih dari satu simbol,
  `quote_ttl_s` < 10, book lebih dari satu level, batas basi terlalu ketat).
- Hanya order market (swap). Fill = quote Jupiter untuk ukuran order sebenarnya: beli ExactOut
  (qty SOL pasti), jual ExactIn; jumlah yang dikutip harus sama persis dengan qty. ExactOut lebih
  sering tidak punya rute daripada ExactIn, jadi beli bisa ditolak "no route" lebih sering.
- Order pembuka ditolak bila price impact atau deviasi dari mid > `slippage_bps`. Exit
  (guardian/panic) hanya dinilai dari price impact terhadap `risk.emergency_slippage_pct` (mid
  ter-cache bisa tertinggal saat crash). Exit yang terlalu besar diisi sebagian (potongan terbesar
  yang muat batas); guardian menutup sisanya di putaran berikutnya. Exit yang tetap gagal menunggu
  2, 4, 8 ... maks 30 detik per simbol sebelum mencoba lagi; kegagalan exit menyalakan kill switch
  seperti biasa (order baru berhenti).
- Bid adalah quote jual round-trip (beli lalu jual ukuran acuan), jadi stop guardian (bid <= stop)
  terpicu kira-kira setengah spread round-trip lebih awal dari harga tengah: konservatif.
- Kedalaman book untuk R13 = `quote_notional`, bukan kedalaman pool: order dibatasi
  `max_book_share_pct` x `quote_notional` (default 5% x 500 = 25 USDC) walau pool jauh lebih
  dalam. Naikkan `quote_notional` bila perlu order lebih besar (bid/ask jadi sedikit lebih lebar).
- Fee jaringan (5000 + `priority_fee_lamports` lamport) dikonversi ke USDC (harga SOL dari fill,
  atau dari pasar acuan untuk pasangan non-SOL) dan dicatat sebagai fee USDC per fill. Fee
  pool/route sudah ada di dalam quote Jupiter.
- Token wajib terdaftar di `tokens` (mint, decimals; token base juga `reference`); SOL native
  wajib ada karena fee dibayar dalam SOL. Simbol yang tidak terdaftar ditolak.
- `taos backtest` memakai candle acuan dengan fee/slippage konstan (`--fee-bps`, mis. 30, dan
  `--slippage-bps`); price impact Jupiter historis tidak tersedia (tercatat di catatan hasil).
- Jalankan sebagai layanan terpisah: `sudo systemctl start taos-run@jup-paper`.

### Paper DEX EVM di Base lewat Uniswap v3 (F7-4)

Swap token spot di **Base** hanya **paper** (B47; signer EVM dan live menyusul). Harga eksekusi
dari kontrak Uniswap v3 **QuoterV2** lewat `eth_call` (simulasi read-only, tanpa wallet, tanpa
transaksi) ke RPC publik gratis `https://mainnet.base.org`; candle dari pasar acuan Binance publik.
Profil terpisah, misalnya `uni-paper`:

```bash
sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos init uni-paper
```

`/var/lib/taos/profiles/uni-paper/config.yaml`:

```yaml
base_currency: USDC               # = token quote (pasangan X/WETH tidak didukung)
equity_allocation: 1000
venues:
  uni:
    type: paper
    chain: base                   # EVM; bagi Risk Engine tetap spot (long saja)
    slippage_bps: 50              # batas price impact swap pembuka (<= emergency_slippage_pct)
    quote_notional: 500           # ukuran acuan bid/ask = level pertama book R13, dalam USDC
    quote_ttl_s: 5                # default Base: 10 item feed / 5 s, segar untuk risk default
    fee_tiers: [500, 3000]        # default; tiap tier +2 item per quote (100/10000 opsional)
    # rpc_url: https://...        # opsional; default RPC publik Base
    # quoter_address: 0x...       # opsional; default QuoterV2 resmi Base
    tokens:
      WETH: {address: "0x4200000000000000000000000000000000000006", decimals: 18, reference: ETH/USDT}
      USDC: {address: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", decimals: 6}
risk:
  allowlist:
    uni: [WETH/USDC]
```

- **Stop di DEX hanya dijaga stop guardian dan hanya bekerja selama Pi (layanan `taos run`)
  hidup.** Uniswap tidak punya stop native: bila Pi mati, listrik padam, atau jaringan putus,
  tidak ada yang menutup posisi. Karena itu R8 membatasi order ke 1% ekuitas.
- Alamat kontrak wajib ber-checksum EIP-55 (salin apa adanya dari sumber resmi; huruf kecil
  semua ditolak). ETH native = **WETH** untuk quote (pool v3 hanya memegang ERC-20); WETH wajib
  terdaftar karena gas dibayar dalam ETH.
- **Budget laju.** RPC publik Base membatasi ~25 **item** JSON-RPC per detik per IP (tiap item di
  dalam batch dihitung; diukur review #136). Di atas itu jawabannya `-32007 "25/second request
  limit reached"` per item atau HTTP 429. TAOS memakai 20 item/s (ruang aman 20%): 10 untuk feed
  harga + guardian (boleh menunggu, di-retry) dan 10 untuk order (quote fill + potongan exit; tidak
  pernah menunggu: habis/batas laju = order ditahan `VenueBackoffError`, tanpa swap). Satu quote =
  1 + 2 x jumlah `fee_tiers` item (default 5); chain id dicek sekali. Loader menolak config yang
  tidak muat (TTL terlalu pendek untuk jumlah simbol x item, book lebih dari 1 level dengan 2 tier,
  batas basi risk / guardian lebih pendek dari `quote_ttl_s` + poll + 2, +1 s bila beli + jual tidak
  muat jalur feed sekaligus). Bila memakai `quote_ttl_s: 10`, naikkan `risk.max_price_age_s` dan
  `risk.stop_attach_timeout_s` ke 15 seperti profil Jupiter.
- **Satu profil Base per IP.** Budget sisi klien hanya mengatur proses itu sendiri; profil Base
  lain, `taos doctor`, atau alat lain di IP yang sama berbagi batas 25 item/s penyedia.
- **Cek token saat start.** `taos run` menolak start bila alamat token tidak punya kontrak
  (`eth_getCode` kosong), `decimals()` on-chain berbeda dari config, QuoterV2 tidak ada, atau RPC
  bukan chain 8453. (Untuk Solana, cocokkan mint dan desimal dengan explorer secara manual.)
- `rpc_url` opsional; **jangan menaruh kunci API di URL** (URL bisa muncul di log dan pesan error).
- Hanya order market (swap). Fill = quote QuoterV2 untuk ukuran order sebenarnya di tier fee
  terbaik: beli `quoteExactOutputSingle` (qty WETH pasti), jual `quoteExactInputSingle`.
  QuoterV2 tidak memberi price impact: impact = selisih rate quote order vs quote acuan 1/100
  ukuran di tier yang sama (batch yang sama). Order pembuka ditolak bila impact atau deviasi dari
  mid > `slippage_bps`. Exit hanya dinilai dari impact terhadap `risk.emergency_slippage_pct`;
  exit kebesaran diisi sebagian, exit yang tetap gagal menunggu 2, 4, 8 ... maks 30 detik per
  simbol (sama dengan Jupiter). Short dan jual melebihi saldo ditolak.
- Fee gas = (`gasEstimate` QuoterV2 + 21000) x `eth_gasPrice`, dalam ETH, dikonversi ke USDC
  (harga dari fill untuk WETH/USDC, selain itu dari acuan `reference` WETH, mis. ETH/USDT) dan
  dicatat sebagai fee USDC per fill. Angka ini di bawah biaya nyata: overhead router
  (SwapRouter02) dan fee data L1 Base tidak termasuk. Fee pool ada di quote.
- RPC yang ternyata bukan chain 8453 ditolak; data basi berarti order ditolak (fail-closed).
- `taos backtest` memakai candle acuan dengan fee/slippage konstan; impact dan gas historis
  tidak tersedia (tercatat di catatan hasil).
- Jalankan sebagai layanan terpisah: `sudo systemctl start taos-run@uni-paper`.

### Hyperliquid testnet live_micro (F6L)

Order sungguhan di **Hyperliquid testnet** (B37; mainnet ditolak saat start: "mainnet belum
didukung"). Profil baru dan kosong, misalnya `hl-testnet` (journal bekas paper ditolak):

```bash
sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos init hl-testnet
```

`/var/lib/taos/profiles/hl-testnet/config.yaml`:

```yaml
mode: live_micro                  # B39: testnet langsung live_micro, tanpa shadow
base_currency: USDC
equity_allocation: 100            # modal TAOS di akun testnet (USDC)
venues:
  hl:
    type: ccxt
    exchange: hyperliquid
    market: perp
    testnet: true
    market_slippage_pct: 0.5      # order market = limit IOC di mid ± 0.5% (<= risk.emergency_slippage_pct)
    dead_man_interval_s: 60       # scheduleCancel diperbarui tiap 60 s ...
    dead_man_deadline_s: 180      # ... dengan tenggat 3 menit ke depan (harus > interval, >= 5 s)
risk:
  allowlist:
    hl: ["BTC/USDC:USDC", "ETH/USDC:USDC"]
  max_leverage: 3
  max_micro_order_usd: 15         # Hyperliquid menolak order < 10 USDC
```

Dua rahasia, **diketik sendiri oleh operator langsung di Pi** (jangan lewat chat, email, atau
screenshot). Private key akun utama **tidak pernah** dibutuhkan; buat API wallet di
app.hyperliquid-testnet.xyz → API, lalu salin private key API wallet itu:

```bash
sudo -u taos nano /var/lib/taos/profiles/hl-testnet/.env
#   HYPERLIQUID_ACCOUNT_ADDRESS=0x...   # alamat akun utama (publik)
#   HYPERLIQUID_API_WALLET_KEY=0x...    # private key API wallet (bisa trading, tidak bisa withdraw)
sudo -u taos chmod 600 /var/lib/taos/profiles/hl-testnet/.env
taos doctor --profile hl-testnet --live
```

`doctor --live` memeriksa konektivitas testnet, aset allowlist, saldo akun, dan bahwa API wallet
memang agent akun itu. `taos run` menolak start bila verifikasi gagal (kecuali
`withdraw_permission_acknowledged: true` di venue, setelah Anda memeriksanya sendiri).

- **Shadow tidak didukung** untuk Hyperliquid (posisi/funding perps tidak disimulasikan shadow).
  `taos profile promote` mengikuti B39: hanya testnet yang boleh tanpa shadow; mainnet nanti tetap
  wajib shadow.
- **Dead-man switch (B40):** selama `taos run` hidup, `scheduleCancel` dimajukan tiap
  `dead_man_interval_s`. Bila Pi mati atau jaringan putus lebih lama dari `dead_man_deadline_s`,
  Hyperliquid membatalkan semua order terbuka. Diasumsikan **stop proteksi ikut batal** (belum
  terbukti, dicek di F6L-4): saat start berikutnya rekonsiliasi memasang ulang stop dari journal
  (harga stop yang sama, tidak pernah dilonggarkan), dan order pembuka baru ditolak sampai setiap
  posisi punya stop yang terkonfirmasi hidup. Heartbeat gagal hanya peringatan di log
  (`taos.deadman`), tidak menghentikan trading; tenggat yang terlewat dicatat ERROR sekali.
  Bila Telegram aktif (`notify_level` bukan `none`), operator menerima pesan saat heartbeat gagal
  3 kali beruntun, saat tenggat terlewat, dan saat pulih — sekali per episode (#126). Pesan hanya
  menyebut jenis error, bukan pesan mentah venue.
- Satu posisi tanpa stop terverifikasi menahan order pembuka di **semua** simbol venue itu, dan
  setiap order pembuka di Hyperliquid didahului satu sync penuh dengan venue (lebih lambat, tetapi
  stop yang hilang terpasang ulang lebih dulu). Penolakan ini tidak memicu cooldown: menutup atau
  mengurangi posisi tetap bisa.
- Saat start, heartbeat pertama dikirim **sebelum** rekonsiliasi, supaya tenggat basi dari run
  yang crash tidak membatalkan stop yang baru dipasang ulang.
- `systemctl stop` (shutdown bersih, juga saat start gagal di tengah jalan) membatalkan dulu order
  pembuka yang masih terbuka (stop proteksi dibiarkan), lalu **menghapus** jadwal pembatalan,
  sehingga stop tetap hidup di venue selama TAOS mati. Bila pembatalan entry gagal atau tidak
  pasti, jadwal dibiarkan terpasang (venue yang membatalkan semuanya) dan dicatat di log. Yang
  dijaga dead-man hanya kematian mendadak.
- Hyperliquid membatasi berapa kali jadwal benar-benar terpicu per hari; memperbarui tenggat
  sebelum lewat tidak dihitung.
- Fee estimasi R-check: taker 4,5 bps. Data pasar dari endpoint `info` testnet (harga testnet
  berbeda dari mainnet).
- **Dana testnet:** faucet testnet hanya untuk akun yang sudah pernah deposit di mainnet. Akun
  operator belum punya dana testnet, jadi uji sungguhan F6L-4 (stop native ≤ 10 s, rekonsiliasi,
  dead-man) **ditunda** sampai akun testnet aktif; profil di atas belum dijalankan.

### Dashboard web hanya-baca (F8, B46)

Satu halaman untuk memantau profil: mode, venue, PID daemon, kill switch, ekuitas, PnL hari ini,
drawdown, posisi (perps: sisi, leverage, harga likuidasi, margin), order aktif termasuk stop,
sinyal terakhir dengan keputusan/alasan risk, rekonsiliasi terakhir, strategi aktif, biaya LLM
hari ini vs budget, papan pipeline (run, tugas, pemutus, usulan terakhir; lihat bagian papan di
bawah), dan notice terbaru. Halaman memuat ulang sendiri tiap 15 detik.

Dashboard **hanya membaca**: tidak ada tombol kill/panic/order, setiap metode selain GET/HEAD
dijawab 405, dan journal dibuka SQLite `mode=ro`. Aksi tetap lewat `taos kill/panic` atau Telegram.
Dashboard **tidak membaca `.env`** profil: kunci API venue/LLM tidak pernah dimuat ke prosesnya.

1. Buat token per profil di berkas khusus `dashboard.token` (wajib; tanpa token, token pendek,
   izin longgar, symlink, atau token yang sama di dua profil, dashboard menolak start):

   ```bash
   sudo -u taos sh -c "umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' \
     > /var/lib/taos/profiles/binance-live/dashboard.token"
   sudo -u taos cat /var/lib/taos/profiles/binance-live/dashboard.token   # salin ke password manager
   ```

   Berkas harus milik user yang menjalankan dashboard dan berizin 600. Token hanya membuka
   profilnya sendiri, jadi profil paper boleh dilihat orang lain tanpa membuka profil live.
   (Versi awal PR ini memakai `DASHBOARD_TOKEN` di `.env`; itu sudah tidak dipakai. Hapus baris
   itu dari `.env` bila sempat ditambahkan, karena `.env` hanya menerima rahasia yang dikenal.)

2. Jalankan (foreground, Ctrl-C berhenti) atau sebagai layanan:

   ```bash
   taos dashboard --profile binance-live                 # 127.0.0.1:8787
   taos dashboard --profile binance-live --profile paper # beberapa profil, token masing-masing
   taos dashboard --all                                  # semua profil
   # layanan (satu profil):
   sudo install -m 644 /opt/taos/deploy/taos-dashboard@.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now taos-dashboard@binance-live
   ```

3. Buka dari laptop. **Cara utama: SSH tunnel** (dashboard tetap hanya di loopback Pi):

   ```bash
   ssh -N -L 8787:127.0.0.1:8787 yay@<pi>
   # browser laptop: http://127.0.0.1:8787/?token=<isi dashboard.token>
   ```

   `?token=` hanya sekali: server menukarnya dengan cookie sesi acak (HttpOnly, SameSite=Strict,
   12 jam, hilang saat dashboard restart) lalu mengalihkan ke `/`. Untuk memantau beberapa
   profil di satu halaman, buka tautan `?token=` tiap profil bergantian di browser yang sama;
   sesinya digabung. Bila sesi kedaluwarsa, halaman meminta tautan `?token=` dibuka lagi.

   **Lewat Tailscale** (tanpa SSH): set alamat Tailscale Pi di config profil pertama, lalu buka
   `http://<ip-tailscale-pi>:8787/?token=...` dari perangkat di tailnet yang sama.

   ```yaml
   dashboard:
     bind: 100.x.y.z   # `tailscale ip -4` di Pi; config hanya menerima loopback atau 100.64.0.0/10
     port: 8787
     allowed_hosts: [pi.tailnet-xxxx.ts.net]   # opsional: nama MagicDNS bila dibuka lewat nama
   ```

   Header `Host` dibatasi (anti DNS rebinding): hanya loopback, `localhost`, IP bind, atau nama
   di `allowed_hosts`; selain itu 421. Request yang ditandai browser `Sec-Fetch-Site: cross-site`
   ditolak 403. Alamat LAN hanya lewat `--bind <ip>` eksplisit (dicetak peringatan); `0.0.0.0`
   atau `::` butuh tambahan `--allow-wildcard`. Unit systemd hanya mengizinkan koneksi dari
   loopback dan Tailscale (`IPAddressAllow`); bind LAN butuh override `systemctl edit`.

**Catatan keamanan**

- **HTTP polos, tanpa flag `Secure`** pada cookie (kecuali TLS diaktifkan, lihat bagian B58): disengaja. Lewat SSH tunnel lalu lintas
  terenkripsi SSH, lewat Tailscale terenkripsi WireGuard, dan browser menolak cookie `Secure` di
  `http://`. Jangan pernah membuka dashboard ke internet atau Wi-Fi umum.
- **Token di URL awal tercatat di riwayat browser.** Setelah login pertama, hapus entri itu dari
  riwayat (atau pakai jendela privat). Untuk skrip selalu pakai header:
  `curl -H "Authorization: Bearer <token>" http://127.0.0.1:8787/api/summary.json`. Ganti token
  (tulis ulang `dashboard.token`, restart dashboard) bila riwayat browser mungkin terbaca orang
  lain.
- 10 percobaan token gagal dalam 5 menit dari satu alamat (IPv6 per /64) membuat alamat itu
  ditolak (429) selama 5 menit. Cookie sesi yang kedaluwarsa tidak dihitung gagal.
- Koneksi lambat: tiap koneksi diberi waktu 10 detik, maksimum 16 koneksi serentak (kelebihan
  langsung ditutup), baris permintaan maks 8 KiB dan header maks 16 KiB.
- Profil yang DB-nya terkunci, sedang dimigrasi, atau config-nya rusak tampil sebagai kotak
  error (kelas error + pesan tanpa path absolut); profil lain tetap tampil. Log akses ke
  stderr/journalctl tidak memuat token.

**Opsional: dashboard sebagai user terpisah.** Agar proses dashboard bahkan tidak bisa membaca
`.env`, jalankan sebagai user lain (mis. `taos-dash`) yang tergabung di grup `taos` dan hanya
diberi baca ke `config.yaml`, `skills/`, `run.lock`, dan journal; `.env` tetap 600 milik `taos`.
Berkas `dashboard.token` dibuat milik `taos-dash` (600). Ganti `User=`/`Group=` di unit lewat
`systemctl edit taos-dashboard@<profil>`. **Caveat WAL:** SQLite tetap perlu menulis `trades.db-shm`
(memori bersama pembaca) dan bisa perlu membuat `-shm`/`-wal` bila belum ada, walaupun DB dibuka
`mode=ro`; beri grup itu izin tulis pada kedua berkas tersebut (atau folder profil). Tanpa itu
profil tampil sebagai kotak error `unable to open database file`. DB utama tetap tidak bisa
ditulis lewat koneksi `mode=ro`.

### Control room web (U1, B58): API `/api/v1`, SPA `/app`, Tailscale saja

Dashboard menjadi control room bertahap. **U1 hanya-baca**: API JSON berversi `/api/v1/*`
(kontrak: `docs/specs/U1-ui-api.md`), stream SSE `/api/v1/stream`, dan SPA di `/app`. Bila build
SPA ada di `src/taos/dashboard/webapp/` (ikut terpasang lewat `uv sync`), `/` mengalihkan ke
`/app/`; halaman lama tetap di `/legacy`. Tidak ada tombol order/kill: aksi tetap lewat CLI/Telegram.
Build SPA dimuat ke memori saat start: setelah memasang build baru jalankan
`sudo systemctl restart taos-dashboard@<profil>`.

**Akses hanya lewat Tailscale** (atau SSH tunnel). Jangan pernah membuka port dashboard ke
internet/Wi-Fi umum. Unit systemd sudah membatasi sumber ke loopback + `100.64.0.0/10`
(`IPAddressAllow`): itu lapisan kedua, jangan dilebarkan. **Asumsi firewall:** tidak ada
port-forward/NAT ke port dashboard dan firewall host (nftables/ufw) tidak membuka port itu di
antarmuka selain `tailscale0`; mode tailnet juga menolak start bila alamat bind bukan milik
antarmuka `tailscale*` (di Linux; platform lain hanya peringatan), karena 100.64.0.0/10 juga dipakai
CGNAT ISP.

**Mode akses** (`dashboard.auth` di config profil pertama):

- `token` (bawaan, perilaku lama): token per profil di `dashboard.token`; SPA login di `/app`
  dengan isi berkas itu (`POST /api/v1/login`, cookie sesi). `?token=` dan `Bearer` tetap jalan.
- `tailnet`: **tanpa login sama sekali**. Identitas = alamat peer socket Tailscale (header
  `X-Forwarded-For` dkk. diabaikan); `dashboard.token` tidak dibaca; semua profil yang dilayani
  terlihat. Bind wajib loopback atau IP Tailscale (`--bind` LAN/wildcard ditolak, juga dengan
  `--allow-wildcard`). Baris start dan `taos doctor` menyatakannya terus terang.

  ```yaml
  dashboard:
    auth: tailnet
    bind: 100.x.y.z                      # tailscale ip -4
    allowed_hosts: [pi.tailnet-xxxx.ts.net]
    allowed_peers: [100.101.102.103]     # opsional: hanya perangkat Anda (lihat `tailscale status`)
  ```

  Proses lokal Pi (harness agent lain, proxy, daemon tunnel) **bukan** operator: peer loopback dan
  alamat Tailscale milik Pi sendiri ditolak (koneksi ditutup tanpa jawaban), begitu pula `Host:
  localhost`. Hanya untuk test lokal atau proxy lokal yang disengaja: `trust_loopback: true`.
  `taos doctor` tidak memerlukan akses ke dashboard. Bila beberapa profil dilayani satu proses,
  `auth`, `bind`, `port`, `allowed_peers`, `allowed_hosts`, `trust_loopback`, dan path TLS wajib
  sama di semua config profil itu (start ditolak bila beda); baris `effective:` saat start
  menampilkan nilai yang berlaku.

  Konsekuensi: setiap perangkat di tailnet (termasuk perangkat yang di-*share* ke tailnet) adalah
  "operator" kecuali `allowed_peers` diisi; ponsel yang hilang dalam keadaan tidak terkunci =
  akses dashboard. Isi `allowed_peers` dengan alamat 100.x perangkat Anda sendiri (`tailscale
  status`, kolom pertama). Host allowlist (421) dan penolakan cross-site (403) tetap berlaku di
  semua route; itulah pelindung terhadap DNS rebinding/halaman jahat di browser Anda. Aksi tulis
  di tahap berikutnya akan memakai identitas yang sama ditambah konfirmasi eksplisit dan
  `Origin` same-origin.

**TLS opsional** (browser ponsel memaksa `https://`; TLS di sini bukan untuk membuka dashboard ke
publik):

```yaml
dashboard:
  tls_cert: /var/lib/taos/tls/fullchain.pem
  tls_key: /var/lib/taos/tls/privkey.pem
```

Start ditolak bila berkas hilang, symlink, kunci bukan milik user `taos` atau izinnya lebih longgar
dari 600/400, sertifikat dan kunci tidak cocok, atau sertifikat kedaluwarsa. Peringatan (tidak
gagal) bila kedaluwarsa < 14 hari atau nama sertifikat tidak mencakup `allowed_hosts`. Sertifikat
yang diperbarui dimuat ulang tanpa restart (dicek paling sering sekali semenit; berkas rusak =
sertifikat lama tetap dipakai + error di log). Dengan TLS: cookie `Secure`, HSTS `max-age=86400`
(tanpa includeSubDomains/preload), URL dicetak `https://`. HTTP polos ke port TLS gagal handshake.

Sertifikat Let's Encrypt untuk nama yang menunjuk IP privat (Tailscale) hanya bisa lewat
**DNS-01** (HTTP-01 butuh port 80 publik). Langkah umum:

1. Pakai nama di domain Anda (mis. `pi.contoh.id`) dengan record A ke IP Tailscale Pi, atau nama
   MagicDNS `*.ts.net` lewat `tailscale cert` (bila fitur HTTPS tailnet aktif).
2. Terbitkan dengan klien ACME yang mendukung DNS-01 untuk penyedia DNS Anda (mis. `certbot
   --preferred-challenges dns` + plugin DNS, atau `lego`/`acme.sh`), token API DNS disimpan di
   luar repo dan di luar profil TAOS.
3. Klien ACME menulis symlink (`/etc/letsencrypt/live/...`) dan kunci milik root; dashboard menolak
   keduanya. Pasang **hook deploy** yang menyalin pasangan cert+kunci ke folder milik `taos`
   secara atomik (tulis ke berkas sementara di folder yang sama, `chmod 600`/`644`, lalu `mv`
   kunci dan sertifikat berurutan dalam satu hook; dashboard memuat ulang setelah keduanya
   berubah, dan pasangan yang belum cocok cukup membuat sertifikat lama tetap dipakai), mis.
   `/etc/letsencrypt/renewal-hooks/deploy/taos-dashboard`:

   ```sh
   #!/bin/sh
   set -eu
   dst=/var/lib/taos/tls
   install -d -o taos -g taos -m 700 "$dst"
   install -o taos -g taos -m 600 "$RENEWED_LINEAGE/privkey.pem" "$dst/.privkey.pem.new"
   install -o taos -g taos -m 644 "$RENEWED_LINEAGE/fullchain.pem" "$dst/.fullchain.pem.new"
   mv "$dst/.privkey.pem.new" "$dst/privkey.pem"
   mv "$dst/.fullchain.pem.new" "$dst/fullchain.pem"
   ```

   `/api/v1/session` (`tls_status`) dan `taos doctor` (`dashboard:tls`) menampilkan sisa hari dan
   error muat ulang terakhir, jadi sertifikat kedaluwarsa/gagal dimuat terlihat di UI.
   Penyalinan pertama secara manual: salin hasil ke folder milik `taos`: `sudo install -d -o taos -g taos -m 700 /var/lib/taos/tls`,
   lalu `sudo install -o taos -g taos -m 644 fullchain.pem /var/lib/taos/tls/` dan
   `sudo install -o taos -g taos -m 600 privkey.pem /var/lib/taos/tls/` (bukan symlink ke
   `/etc/letsencrypt/live`; pakai hook deploy klien ACME untuk menyalin ulang saat renew).
4. `taos doctor --profile <p>` menampilkan `dashboard:tls` (masa berlaku, nama), lalu restart
   dashboard sekali; pembaruan berikutnya terbaca sendiri.

**Cara siap pakai dengan certbot + Cloudflare** (hook ada di `deploy/acme/`; certbot dan timernya
biasanya sudah terpasang). Token DNS dibaca dari berkas env milik operator, tidak disalin:

```bash
sudo install -d -m 755 /usr/local/lib/taos-acme
sudo install -m 755 /opt/taos/deploy/acme/*.sh /usr/local/lib/taos-acme/
sudo certbot certonly --manual --preferred-challenges dns --key-type ecdsa \
  --manual-auth-hook /usr/local/lib/taos-acme/cf-auth.sh \
  --manual-cleanup-hook /usr/local/lib/taos-acme/cf-cleanup.sh \
  --deploy-hook /usr/local/lib/taos-acme/deploy.sh \
  -d <nama-host> --non-interactive --agree-tos
```

Hook tersimpan di konfigurasi renewal, jadi `certbot.timer` memperpanjang sendiri dan hook deploy
menyalin ulang ke `/var/lib/taos/tls`. Lalu set di `dashboard:` semua profil yang dilayani
(nilainya harus sama): `tls_cert: /var/lib/taos/tls/fullchain.pem`,
`tls_key: /var/lib/taos/tls/privkey.pem`. Port 443 butuh `CAP_NET_BIND_SERVICE` (drop-in unit:
`AmbientCapabilities=` dan `CapabilityBoundingSet=` keduanya `CAP_NET_BIND_SERVICE`).

**Data dari daemon.** Proses dashboard tidak punya internet (`IPAddressDeny=any`). Quote,
transport data pasar, dan candle grafik diminta ke `taos run` lewat `rpc.sock` dengan dua metode
baca-saja (`market`, `candles` dari cache `market.duckdb`); paling banyak satu panggilan per profil
sekaligus + cache singkat, jadi `taos kill` tetap terlayani. Daemon mati = `unavailable`, bukan
angka karangan. Migrasi trades `0012` menambah indeks waktu untuk daftar API; jalankan `taos run`
sekali setelah upgrade (dashboard menolak DB yang belum dimigrasi).

**Layar U2 (B59, tetap hanya-baca; kontrak `docs/specs/U2-ui-api.md`).** Logs, Audit, detail
Strategi, Riset & Pipeline, dan Agent. **Log** dibaca dari berkas profil sendiri
`<profil>/logs/taos.log` (+ cadangan rotasi `.1`..`.5`), bukan journald: dashboard berjalan sebagai
user `taos` yang sama sehingga tidak perlu grup `systemd-journal` atau perubahan sandbox unit.
Berkas dibuka `O_RDONLY|O_NOFOLLOW` (symlink ditolak), tiap baris disensor ulang, panjang dan total
byte dibatasi; ekor langsung lewat stream SSE yang sama (`/api/v1/stream?logs=<profil>`, kuota
stream U1). Keluaran yang tidak lewat logging Python (crash sebelum logging dipasang, pesan systemd)
tetap hanya di `journalctl -u taos-run@<profil>`. Migrasi trades `0013` dan state `0013` menambah
indeks untuk feed audit, event, dan sesi agent: setelah upgrade jalankan `taos run` sekali (sampai
itu API journal menjawab `503 unavailable`; layar Logs tetap jalan karena tidak membaca DB). Tidak
ada metode RPC baru. Hasil backtest tidak disimpan proyek, jadi UI tidak menampilkannya.
(Sejak U3: job backtest yang dimulai dari web disimpan dan tampil; lihat bagian berikut.)

### Aksi tulis dari web (U3, B60): pemisahan hak, identitas Tailscale, aksi

Kontrak: `docs/specs/U3-ui-api.md`. Aksi web (kill, panic, resume, pause/un-pause strategi, run
pipeline, job backtest, keputusan usulan memori, chat operator) **dieksekusi daemon** lewat socket
kedua `<profil>/rpc-ui.sock` dengan jalur yang sama dengan CLI/Telegram. Dua syarat B58 wajib
terpasang, kalau tidak dashboard tetap hanya-baca dan menyebut alasannya (`act_reason`).

**1. Pemisahan hak (sekali, sebagai root).** Dashboard berjalan sebagai user `taos-dash` (grup
`taos-ui`), bukan `taos`. Ia hanya bisa membaca config/skills/logs/journal (0640, folder 2750
setgid), membaca `-wal`/`-shm` SQLite tanpa menulis, dan menyambung ke `rpc-ui.sock` (0660). Ia
tidak bisa membaca `.env`/kunci/signer, menyambung ke `rpc.sock`, atau menulis apa pun di
`/var/lib/taos`.

```bash
cd /opt/taos
sudo systemctl stop taos-run@binance-live taos-dashboard@binance-live   # WAJIB dulu (lihat bawah)
sudo deploy/provision-dashboard-user.sh binance-live      # idempoten; tanpa argumen = semua profil
sudo install -m 644 deploy/taos-dashboard@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start taos-run@binance-live                 # daemon membuat rpc-ui.sock + izin 0640
sudo systemctl start taos-dashboard@binance-live           # kini sebagai taos-dash
sudo -u taos-dash TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos dashboard-check-access --profile binance-live
sudo -u taos TAOS_HOME=/var/lib/taos /opt/taos/.venv/bin/taos doctor --profile binance-live   # baris dashboard:privsep
```

`sudo` membuang `TAOS_HOME` (env_reset): tanpa `TAOS_HOME=/var/lib/taos` di baris perintah,
`dashboard-check-access` dan `doctor` mencari profil di home user tersebut.

**Beberapa profil, satu dashboard.** Config `dashboard:` (bind, port, TLS, operators) harus sama di
semua profil yang dilayani satu proses, jadi dua instance `taos-dashboard@a` dan
`taos-dashboard@b` dengan config identik **bentrok** (yang kedua gagal "Address already in use",
terbukti di gladi Linux). Jalankan SATU instance yang melayani semua profil, dengan
`InaccessiblePaths` untuk rahasia profil tambahan:

```bash
sudo systemctl edit taos-dashboard@binance-testnet     # isi drop-in:
#   [Service]
#   ExecStart=
#   ExecStart=/opt/taos/.venv/bin/taos dashboard --profile %i --profile hl-perps-paper
#   InaccessiblePaths=-/var/lib/taos/profiles/hl-perps-paper/.env -/var/lib/taos/profiles/hl-perps-paper/rpc.sock -/var/lib/taos/profiles/hl-perps-paper/market.duckdb
sudo systemctl disable --now taos-dashboard@hl-perps-paper   # bila sempat dinyalakan
sudo systemctl restart taos-dashboard@binance-testnet
```

Gladi bersih Linux sebelum deploy: `deploy/rehearsal/run.sh` di Mac (lihat
`deploy/rehearsal/README.md`).

`dashboard-check-access` harus `ok` di semua baris (`.env` EACCES, `rpc.sock` EACCES, folder
profil tidak bisa ditulis, `trades.db`/`state.db` terbuka hanya-baca, `rpc-ui.sock` menerima
koneksi). Skrip berjalan sebagai root, jadi ia **menolak jalan selagi `taos-run@<profil>` aktif**
(daemon bisa membuat berkas di tengah jalan; `--force` hanya bila Anda yakin) dan **tidak pernah
mengikuti symlink**: symlink apa pun di bawah folder profil membuatnya berhenti sebelum ada yang
diubah (hapus/ganti symlink itu dulu); chgrp/chown memakai `-h`. Skrip provisi tidak pernah
membaca/mengubah isi `.env` atau kunci (hanya
`chmod go-rwx`), tidak memberi grup hak tulis apa pun, dan membiarkan `market.duckdb`/`rpc.sock`
privat. Mode token: `dashboard.token` menjadi milik `taos-dash` (600). Kunci TLS
(`dashboard.tls_key`) harus milik `taos-dash` (600) dan foldernya harus bisa dimasuki `taos-dash`
(folder `/var/lib/taos/tls` dari langkah TLS di atas berizin 700 milik `taos`: dashboard gagal
start dengan "cannot read TLS certificate ... Permission denied"):

```bash
sudo chown taos-dash: /var/lib/taos/tls/fullchain.pem /var/lib/taos/tls/privkey.pem
sudo chmod 755 /var/lib/taos/tls            # kunci tetap 600; sertifikat publik 644
```

`taos doctor` (sebagai `taos`) lalu menilai kunci untuk `taos-dash` tanpa membacanya; masalah
TLS dashboard hanya `warn` dan tidak menghentikan `taos-run@`. Bila memakai certbot, jalankan
hook `deploy/acme/deploy.sh` dengan `TAOS_TLS_OWNER=taos-dash` (mis. `Environment=` di unit
certbot atau baris `export` di skrip pembungkus hook).

Kenapa SQLite tetap jalan tanpa hak tulis: `-wal`/`-shm` mewarisi izin DB (0640) dan SQLite
membaca indeks WAL yang hanya-baca di memori; saat daemon berhenti (tanpa `-wal`) dashboard
membuka DB `immutable`. Hak tulis grup pada `-shm` atau folder profil ditolak dengan sengaja:
`-shm` yang bisa ditulis dashboard bisa merusak indeks yang dipercaya checkpointer daemon, dan
folder yang bisa ditulis memungkinkan menanam `-wal` yang diputar ulang daemon.

**2. Identitas dari Tailscale.** Dalam `dashboard.auth: tailnet` dashboard menanyakan `whois`
ke LocalAPI tailscaled (`/var/run/tailscale/tailscaled.sock`, bisa diganti lewat
`dashboard.tailscale_socket`) untuk tiap peer. Hanya login di daftar ini yang boleh beraksi (sama di semua profil yang
dilayani; daemon membaca daftar yang sama dari config-nya sendiri):

```yaml
dashboard:
  auth: tailnet
  operators: [nama@contoh.com]           # login Tailscale (lihat: tailscale whois <ip-ponsel>)
  operator_nodes: [nXXXXXXXXCNTRL]       # opsional: hanya node ini (StableID, `tailscale status --json`)
  chat_toolsets: [market, account, journal, memory]   # bawaan; diiris dengan toolset Telegram
  chat_allow_trade: false                # true + 'trade' di chat_toolsets = chat web boleh usul order
```

Chat web memakai toolset di atas, bukan toolset Telegram apa adanya: `delegate` dan `skill`
tidak pernah boleh untuk web, `trade` hanya dengan `chat_allow_trade: true` (usulan order tetap
lewat Risk Engine -> OMS). Retensi: baris `ui_actions`, `web_chat_turns`, dan `backtest_jobs`
yang sudah selesai dan lebih tua dari 180 hari dihapus saat `taos run` start.

Perangkat bertag (`tag:...`) tidak pernah boleh beraksi. Whois gagal = baca saja. Mode `token`:
semua aksi tulis mati di U3. Peer lokal (loopback atau alamat Tailscale Pi sendiri, mis. browser
/agent di Pi) tidak pernah boleh beraksi, juga dengan `trust_loopback` (`act_reason: local_peer`).
Socket tailscaled hanya dipercaya bila socket asli milik root (bukan symlink); identitas untuk
aksi paling tua 10 s.

`rpc-ui.sock` juga memeriksa uid peer dari kernel (`SO_PEERCRED`): hanya root, user daemon
(`taos`), dan user dashboard (`taos-dash`, atau `TAOS_DASHBOARD_USER` di lingkungan `taos-run@`).
Koneksi lain ditutup tanpa diproses; log `rpc-ui refused a connection from uid N` (sekali per uid
per menit) = ada proses lain di grup `taos-ui` yang mencoba menyambung. Setelah mengubah `operators`: restart `taos-run@` DAN
`taos-dashboard@` (keduanya membaca config saat start).

**Aksi dan aturannya** (ringkas; rinci di spesifikasi §4): kill/panic butuh ketik nama profil;
resume butuh ketik nama profil + alasan, dan mengikuti aturan CLI persis (kill R15/R16 boleh
di-resume operator; sesudahnya R15/R16 tidak memasang kill otomatis lagi sampai 00:00 WIB, order
pembuka tetap ditolak Risk Engine); pause = status `watch` (un-pause hanya membalik pause web yang
masih berlaku); run pipeline hanya pipeline yang dijadwalkan di config; backtest = proses anak
`taos backtest run|walkforward --json`, satu job per profil, CPU 900 s / wall 1200 s / heap 1,5 GiB,
bisa dibatalkan, hasil di state `backtest_jobs`, rentang <= 365 hari dan <= 3 tahun ke belakang,
halaman API publik diberi tempo 2/detik; chat web = chat operator Telegram (desk,
budget, dan antrean yang sama). Setiap aksi dan penolakan tercatat (Audit, jenis `web_action`).
Tetap CLI saja: `taos dex waive-fee` (aturan B56 H1c: hanya saat `taos run` berhenti), baseline,
sweep backtest. Setelan/kunci: U4a; aktivasi/edit/arsip strategi: U4b; promosi: U5 (bagian
berikut; promosi mode dengan checklist + cool-off).

Migrasi state `0014` (tabel `ui_actions`, `backtest_jobs`, `web_chat_turns`) dijalankan `taos run`
saat start; sebelum itu bacaan U3 menjawab `503 unavailable`.

**Kalau web berulah.** `taos kill --profile <p>` (dan `panic --yes`, `resume --yes`) dari shell
Pi SELALU bekerja: CLI menulis journal dulu dan memakai `rpc.sock`, yang tidak terjangkau dan
tidak bisa dihabiskan slotnya oleh web (socket UI punya 4 slot sendiri). Untuk memutus web
seketika: `sudo systemctl stop taos-dashboard@<p>` (daemon tidak terpengaruh). Untuk mematikan aksi
tapi tetap membaca: kosongkan `dashboard.operators` lalu restart `taos-run@<p>` dan
`taos-dashboard@<p>`. Jejak siapa melakukan apa: layar Audit (filter `web_action`) atau
`sqlite3 -readonly state.db "SELECT created_at, action, login, node, peer, status, result_code
FROM ui_actions ORDER BY created_at DESC LIMIT 50"`.

### Setelan dan kunci API dari web (U4a, B61)

Kontrak: `docs/specs/U4-settings-api.md`. Operator (login di `dashboard.operators`, lewat jalur
aksi U3 yang sama) bisa mengubah sebagian `config.yaml` (batas risiko, allowlist, modal, budget
LLM, notifikasi, papan, shutdown) dan men-set/menghapus kunci di `.env`. **Yang menulis selalu
daemon** (`taos run`, user `taos`); dashboard (`taos-dash`) tetap tidak bisa membaca `.env` atau
menulis apa pun. Agent, tool LLM, chat Telegram/web tetap TIDAK bisa mengubah config atau kunci.

**Pasang sekali (unit baru).** Unit `taos-run@` kini punya guard start dan restart dari web:

```bash
cd /opt/taos && git pull && uv sync
sudo install -m 644 deploy/taos-run@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart taos-run@binance-live      # migrasi state 0015..0018 + socket UI (ui.config)
sudo systemctl restart taos-dashboard@binance-live
systemctl cat taos-run@binance-live | grep -E "config-recover|RestartForceExitStatus|LimitCORE"
```

**Alur di layar Settings.** (1) Ubah nilai → (2) ketik nama profil → (3) daemon menolak bila
`config.yaml` berubah sejak layar dimuat (`stale_base`: muat ulang) atau kombinasi tidak valid
(validator yang sama dengan `taos doctor`) → (4) berkas lama disimpan di
`<profil>/.settings-backup/config.yaml.<waktu>` (20 terakhir), berkas baru ditulis atomik dengan
izin yang sama (0640 grup `taos-ui`) → (5) **perubahan baru berlaku setelah restart** (tombol
"Restart daemon" = aksi `daemon-restart`; daemon keluar rapi dengan kode 75 dan systemd
menyalakannya lagi ~16 s kemudian).

**Komentar di `config.yaml` hilang** saat ditulis dari web (berkas ditulis ulang dari isi YAML,
angka tetap persis). Komentar lama tetap ada di backup yang disebut di baris pertama berkas.
Yang ingin mempertahankan komentar: edit lewat shell seperti biasa.

**Pelonggaran di live/live_micro ditunda 30 menit.** Setiap perubahan yang melonggarkan risiko
atau budget (batas lebih besar, `require_stop_loss: false`, simbol baru di allowlist, modal lebih
besar, budget LLM lebih besar) tidak ditulis ke berkas; ia "staged" dan baru ditulis daemon 30
menit kemudian (lalu butuh restart). Mengubah path yang sama lagi = jam mulai dari nol. Membatalkan
(tombol Cancel / aksi `settings-cancel`) dan semua pengetatan (batas lebih kecil, hapus simbol)
langsung. Di paper/shadow tidak ada tunda — **kecuali** daemon yang sedang berjalan masih
live/live_micro (mis. sesudah demosi, sebelum restart) atau ada stage promosi ke live_micro: maka
tetap ditunda (review M2). Menurunkan `notify_level` (lebih sedikit notifikasi) juga dihitung
pelonggaran (review L1). Saat jatuh tempo, bila nilai path itu di berkas sudah berbeda dari nilai
saat ditunda (mis. Anda mengetatkannya lewat shell), pelonggaran **tidak ditulis**: status
`stale`, Audit `settings_staged_stale` (review M1). Lihat yang tertunda: layar Settings atau
`sqlite3 -readonly state.db "SELECT path, value, due_at, status FROM settings_staged ORDER BY created_at DESC LIMIT 20"`.

**Kunci API.** `secret-set` hanya menerima nama di daftar rahasia yang dikenal dan nilai berbentuk
benar (mis. Binance 64 huruf/angka; tanpa spasi/kutip/`#`/`$`/newline/`=`, kecuali `=` di query
URL RPC/heartbeat). Nilai tidak pernah ditampilkan lagi, tidak di log, tidak di audit (hanya nama +
siapa + kapan). `.env` ditulis ulang per baris (baris lain dan komentar tetap), 0600 milik `taos`,
backup di `.settings-backup/.env.<waktu>` (0600, **2 terakhir**; `secret-unset` juga menghapus
baris kunci itu dari semua backup). Kunci baru berlaku setelah restart.

**Kunci venue di profil live/live_micro hanya lewat shell** (review L3): `secret-set` untuk
`BINANCE_*`, `HYPERLIQUID_*`, `SOLANA_RPC_URL` ditolak `venue_key_live_cli_only`. Menghapus kunci
dari web tetap bisa (pencabutan darurat). Ganti kunci:

```bash
sudo systemctl stop taos-run@binance-live
sudo -u taos nano /var/lib/taos/profiles/binance-live/.env      # tetap 0600
sudo -u taos /opt/taos/.venv/bin/taos doctor --profile binance-live --live
sudo systemctl start taos-run@binance-live
```

`HEARTBEAT_URL`/`SOLANA_RPC_URL` dari web harus host publik (tanpa `localhost`, `.local`,
`.internal`, IP privat/loopback/link-local/100.64.0.0/10).

**Config buruk tidak membuat layanan mati total.** Setiap tulis dari web meninggalkan penanda
`.settings-backup/pending.json`. Di setiap start, `taos config-recover` (ExecStartPre pertama,
sebelum doctor) dan `taos run` sendiri memeriksa (review M3):

- **Hanya bila berkas SEKARANG memang tidak bisa start** — `config.yaml` gagal dimuat/validasi,
  mode tidak bisa dijalankan `taos run`, atau pemeriksaan doctor yang bergantung pada berkas gagal
  (izin `.env`, kunci wajib hilang, kunci Hyperliquid, bursa tanpa adapter live) —
  `config.yaml` dipulihkan ke **backup web terbaru yang bisa start**, dengan setiap pengetatan
  berkas sekarang tetap berlaku (batas yang lebih kecil, simbol yang dihapus, mode yang lebih
  rendah tidak pernah dibatalkan). Audit `config_rolled_back` berisi tiap nilai yang berubah.
- **Kegagalan sementara tidak memulihkan apa pun**: jaringan putus, doctor `--live`, OOM, folder
  log, DB, TLS dashboard, crash setelah config dimuat. Layanan dicoba ulang systemd dengan berkas
  yang sama sampai penyebabnya hilang — pengetatan Anda tetap utuh.
- **`.env` tidak pernah dikembalikan**: rotasi atau penghapusan kunci selalu berlaku (kunci yang
  dicabut tidak kembali). Bila daemon tidak bisa start karena kunci dihapus dari web, guard
  mencatat `config_rollback_skipped` dan tidak mengubah apa pun: isi kunci lewat shell (di atas).

Paling banyak satu start gagal (~15 s) untuk berkas yang memang rusak. Edit lewat shell sesudah
tulis web tidak pernah dikembalikan (entri penanda dibuang bila hash berkas berbeda).

```bash
sudo -u taos /opt/taos/.venv/bin/taos config-recover --profile binance-live   # manual, aman diulang
sudo ls -l /var/lib/taos/profiles/binance-live/.settings-backup/
# kembalikan manual berkas tertentu (daemon berhenti dulu):
sudo systemctl stop taos-run@binance-live
sudo -u taos cp /var/lib/taos/profiles/binance-live/.settings-backup/config.yaml.<waktu> \
  /var/lib/taos/profiles/binance-live/config.yaml
sudo systemctl start taos-run@binance-live
```

Bukan field Settings: `mode` (promosi U5, checklist sendiri). Tetap CLI saja: venue/endpoint/ack, signer, `dashboard.*` (siapa operator),
webhook, scheduler, model/provider LLM, membaca nilai kunci. Jejak: Audit filter
`settings_change` atau `sqlite3 -readonly state.db "SELECT created_at, kind, login, paths, secret,
backup FROM settings_changes ORDER BY created_at DESC LIMIT 50"`.

### Editor strategi dari web (U4b, B62)

Kontrak: `docs/specs/U4-strategy-api.md`. Memakai seluruh kerangka aksi U3 (operator Tailscale di
`dashboard.operators`, pemisahan hak, `rpc-ui.sock`): dashboard hanya membaca `skills/` dan
`state.db`; semua tulisan dikerjakan `taos run`. Tidak ada setelan baru.

**Aturan simpan (ingat ini):**

| status berkas | Simpan dari web |
|---|---|
| `draft` | `SKILL.md` ditulis (atomik, izin mengikuti folder: 0640 di profil terprovisi) |
| `active` / `watch` | jadi **versi staged** di `state.db`; berkas yang berjalan TIDAK berubah |
| `archived` | ditolak; pulihkan ke `draft` dulu |

Isi staged baru berjalan setelah **Aktifkan** (tampil isi persis + sha256, ketik nama profil,
dry-run dengan config daemon: jadwal, allowlist, venue, kanal event, override risiko hanya boleh
memperketat) lalu **restart `taos-run@<p>`** — sama dengan `taos skill activate`. Simpan tidak
boleh mengubah `status:` atau `created_by:` (pakai tombol aksinya), wajib berangkat dari sha256
terakhir (bentrok = 409 `base_changed`: muat ulang, gabungkan), maks. 20 000 byte, symlink ditolak.
Strategi buatan agent: simpan ke berkas membatalkan tinjauan (tidak berjalan sampai diaktifkan
ulang); versi staged tidak menyentuh versi yang sudah ditinjau.

**Arsip/pulihkan.** Arsip menghentikan strategi di tick berikutnya (stop posisi terbuka tetap).
Pulihkan hanya ke `watch` atau `draft`, tidak pernah langsung `active`; ingat strategi `watch`
bisa dinaikkan kurator ke `active` (B28) kecuali `pinned: true`.

**Riwayat.** Per strategi: 30 versi `staged` terbaru dan 30 versi simpan/buat/pulihkan terbaru;
`activated`, `baseline` (= isi sebelum tulisan web pertama, termasuk edit dari shell/agent), dan
`archived` tidak pernah dipangkas (review L5). Pulihkan versi lama = buka versinya lalu Simpan. Backtest versi tertentu:
job U3 dengan `version_id` (isi ditulis ke folder sementara privat, berkas profil tidak disentuh).
Audit: jenis `strategy_version` + `web_action`.

Migrasi state `0016` (`strategy_versions`) dijalankan `taos run` saat start; sebelum itu bacaan
versi menjawab `503 unavailable`. Jalur darurat tetap: edit `SKILL.md` dari shell sebagai user
`taos` lalu `taos skill activate <nama>` + restart; `strategy-pause`/`taos kill` selalu tersedia.
Cek riwayat langsung: `sqlite3 -readonly state.db "SELECT id, name, kind, status, login,
created_at FROM strategy_versions ORDER BY id DESC LIMIT 30"`.

### Promosi mode dari web (U5, B63)

Kontrak: `docs/specs/U5-ui-api.md`. Syarat U3 berlaku penuh (pemisahan hak, login di
`dashboard.operators`, daemon berjalan dengan aksi web). Checklist di layar = `taos profile
promote` + gerbang tambahan (kill switch mati, rekonsiliasi `ok` ≤ 180 s untuk tiap venue live,
tidak ada fee transaksi tertunda, pemisahan hak lulus, mode config = mode yang berjalan, config
valid dan `taos doctor` offline lulus untuk mode target). Tidak ada tombol override: kalau ada
yang merah, perbaiki penyebabnya atau pakai CLI/shell secara sadar.

**Shadow → live_micro (satu-satunya promosi di profil yang sama):**

1. Buka checklist, isi profil paper pembanding (`?paper=` = `--paper` CLI). Semua harus hijau.
2. "Promote": ketik nama profil DAN `live_micro`. Hasilnya **staged**, config belum berubah.
3. Tunggu cool-off 15 menit (jam daemon; tidak bisa dipercepat dari web). Selama itu bisa
   dibatalkan ("Cancel"). Jendela commit 60 menit sesudahnya; lewat = stage kedaluwarsa.
4. "Commit": ketik lagi nama profil + `live_micro`. Daemon menilai ULANG seluruh checklist (kill
   switch yang dipasang selama cool-off, rekonsiliasi yang memburuk, dll. menolak commit), lalu
   menulis `config.yaml` lewat penulis setelan U4a (atomik, hanya baris `mode:`, komentar tetap).
   Backup: `<profil>/.settings-backup/config.yaml.<waktu UTC>` (0600, 20 terakhir, folder yang
   sama dengan setelan web) + penanda guard `pending.json`.
5. **Restart daemon**: `taos doctor --profile <p> --live` dulu (cek jaringan/kunci tidak
   dijalankan dari web), lalu tombol "Restart daemon" (aksi U4a `daemon-restart`, ketik nama
   profil; hanya di bawah systemd) atau `sudo systemctl restart taos-run@<p>`. Sampai restart,
   layar menampilkan `restart_required` dan promosi lain ditolak (`restart_pending`). Bila mode
   baru tidak bisa start (mis. kunci venue belum ada), guard start (`taos config-recover`)
   mengembalikan config sebelumnya otomatis (Audit `config_rolled_back`; riwayat promosi tetap
   menyebut `applied`, checklist kembali menunjukkan mode lama).

**Demosi** (live_micro → shadow): ketik nama profil, tanpa jeda, tidak terhalang kill switch atau
rekonsiliasi. Ditolak bila masih ada posisi terbuka (`positions_open`): tutup dulu (panic; stop
native tetap di venue), karena di shadow TAOS tidak lagi mengelola posisi sungguhan. Lalu restart
daemon. Demosi **tidak** membatalkan atau mempercepat pelonggaran setelan yang tertunda (hasil
menyebut `pending_settings`); batalkan sendiri di layar Settings bila perlu (review M2).

**Gerbang 24 jam (review M2).** Promosi ke live_micro ditolak (`recent_loosening`, item
`no_recent_loosening`) bila ada setelan yang dilonggarkan atau ditunda untuk dilonggarkan dalam 24
jam terakhir, atau masih ada pelonggaran tertunda. Jadi "demosi → longgarkan di shadow → promosi
lagi" tidak bisa memotong tunda 30 menit: tunggu 24 jam sejak pelonggaran terakhir. `GET
promotion` dibatasi 30 per menit per perangkat (review L2). Paper → shadow tetap CLI: profil baru (`taos init <p>-shadow`, kunci di `.env`).

**Jejak.** Riwayat: layar promosi atau Audit (filter `promotion`); CLI `--yes` juga tercatat
(`source: cli`). Migrasi state `0017_promotions` dijalankan `taos run` saat start; sebelum itu
riwayat menjawab `503 unavailable`. Kembali ke config sebelumnya secara manual:
`sudo -u taos cp <profil>/.settings-backup/config.yaml.<waktu> <profil>/config.yaml` lalu
restart (lihat bagian setelan U4a).

### Autopilot strategi (A1, B66) — BERBAHAYA

LLM memilih aksi strategi (`activate`, `pause`, `tune`, `backtest`, `hold`) tiap
`autopilot.interval_minutes`; validator kode menolak apa pun di luar pagar (lihat
`docs/specs/A1-autopilot.md` §3). Mati secara default.

**Menyalakan.** Layar Pengaturan → bagian *Autopilot* → `Autopilot on (DANGEROUS)` = `true`
(ketik nama profil). Di profil live/live_micro ini pelonggaran: ditunda 1800 s, lalu ditulis ke
`config.yaml`. Restart daemon (aksi `daemon-restart` atau `sudo systemctl restart taos-run@<p>`).
Log start menampilkan `Autopilot ON (DANGEROUS): every N min ...`. Syarat: kunci LLM profil ada
(tanpa kunci → `halted: no LLM provider key`), `stop_on_daily_loss_pct` < `risk.daily_loss_pct`
dan `stop_on_drawdown_pct` < `risk.max_drawdown_pct` (config ditolak bila tidak).

**Berhenti sendiri (`halted`).** Kill switch aktif, rekonsiliasi venue live tidak `ok`/`dust_only`
(atau > 180 s / belum pernah), rugi hari ini ≥ `stop_on_daily_loss_pct`, drawdown ≥
`stop_on_drawdown_pct`. Telegram `⛔ Autopilot halted ...`, baris `halt` di keputusan, audit
`autopilot-halt`. Siklus hanya **dilewati** (tetap `on`) bila ada fee transaksi tertunda, ekuitas
belum bisa diukur (belum ada snapshot PnL), atau budget LLM hari ini habis.

**Mematikan seketika.**
- Web: panel Autopilot → *Matikan* (ketik nama profil; aksi `autopilot-off`).
- Shell: `sudo -u taos taos autopilot off --profile <p>` (bekerja juga saat dashboard mati).
Siklus yang sedang berjalan membaca state ulang sebelum setiap aksi; sisa aksinya batal.
Untuk mematikan permanen: setel `autopilot.enabled: false` (langsung, bukan pelonggaran).

**Menyalakan lagi setelah `halted`/`off`.** Hanya operator: tulis `autopilot.enabled` dari web
(`false` lalu `true`; `true` ditunda 1800 s di live) lalu restart, atau dari shell setel
`enabled: false` → restart → `enabled: true` → restart. Restart saja TIDAK menyalakan lagi.

**Memeriksa.** `sudo -u taos taos autopilot status --profile <p>` (atau `--json`) = `GET
/api/v1/profiles/<p>/autopilot`: state, alasan, siklus berikutnya, kuota hari ini (WIB), 50
keputusan terakhir (`applied`/`rejected`/`skipped`/`failed`). Aksi yang dijalankan tercatat di
Audit dengan login `autopilot` (`ui_actions.source = autopilot`); biaya LLM di `llm_costs` task
`autopilot`. Aktivasi dan tune strategi aktif (versi staged → `strategy-activate`) berlaku setelah
restart daemon, sama seperti editor web U4b. Migrasi state `0020_autopilot` dijalankan saat start.

### Papan pipeline multi-agent (F8, B49)

Papan tugas di `state.db` (migrasi `0010_pipeline`) menjalankan DAG kecil: pindaian pasar
deterministik → beberapa analis sub-agent → sintesis LLM. **Hasilnya hanya analisis dan teks
usulan ("usulan, bukan order")**; tidak ada yang dieksekusi, order tetap hanya lewat Risk Engine →
OMS. Pekerja papan tidak punya toolset trade/memori/delegasi/akun/journal (ditolak saat start).

- Pekerja berjalan di dalam `taos run` (`pipeline.enabled: true`, default). Tanpa kunci LLM hanya
  `market_scan` yang dikerjakan; analis/sintesis menunggu di status `ready`.
- Template: `<profil>/pipelines/<nama>.yaml` (atau `.yml`/`.json`). Bawaan: `scan-brief` (scan →
  2 analis teknikal → sintesis). Format:

  ```yaml
  description: Pindai mayor lalu ringkas
  tasks:
    - {key: scan, kind: market_scan, payload: {timeframe: 1h, lookback: 24, top: 2}}
    - {key: ta1, kind: analyst_brief, after: [scan], payload: {role: technical_scanner, pick: 1}}
    - {key: news, kind: analyst_brief, payload: {role: macro_news, symbol: BTC/USDT, topic: regulation}}
    - {key: final, kind: synthesis, after: [ta1, news], tolerate_failed: true}
  ```

  `pick: N` = simbol peringkat ke-N dari pindaian; `tolerate_failed: true` = sintesis tetap jalan
  bila sebagian analis gagal. Siklus, dependensi asing, jenis/role/topik tak dikenal, dan angka
  pecahan ditolak saat dimuat.
- Jadwal: `scheduler.pipelines: [{name: scan-brief, every: 4h}]` atau `{name: x, cron: "0 8 * * *"}`
  (zona `scheduler.timezone`). Satu slot = paling banyak satu run (`taos jobs` menampilkan
  `pipeline-<nama>`).
- CLI: `taos board run <nama> -p <profil>` (antrikan; daemon yang mengerjakan),
  `taos board list -p <profil>`, `taos board show <run-id> -p <profil>`,
  `taos board cancel <run-id> -p <profil>` (idempoten).
- Tanpa daemon: `taos board run <nama> -p <profil> --inline` mengerjakan run baru itu di
  foreground dengan handler, budget LLM, dan lease yang sama, lalu mencetak status tiap tugas dan
  usulan akhir berlabel **USULAN, BUKAN ORDER**. Aturannya: ditolak tanpa mengantrikan apa pun
  bila `taos run` sedang memegang profil (pakai perintah tanpa `--inline`); loop trading (guardian,
  sinkron, rekonsiliasi) tidak dinyalakan; hanya run baru itu yang diklaim. Berhenti saat run
  selesai (exit 0), saat tidak ada lagi yang bisa jalan (budget LLM habis, kill switch aktif, kunci
  LLM tidak ada → tugas analis/sintesis tidak punya handler), atau setelah 30 menit; sisa tugas
  tetap di papan untuk daemon (exit 1). Usulan inline tidak dikirim ke Telegram (operator
  melihatnya langsung).
  - Profil `paper`: lock profil dipegang selama berjalan (runtime paper dirakit tanpa loop), jadi
    daemon tidak bisa start di tengahnya.
  - Profil `shadow`/`live_micro` (B57): **opt-in** dengan `pipeline.inline_live: true` (bawaan
    mati → ditolak). Tidak ada runtime yang dirakit (tanpa OMS, venue, kunci bursa, signer) dan
    **lock profil TIDAK dipegang**: daemon dan stop guardian-nya tetap bisa (re)start kapan saja,
    lalu ikut mengerjakan papan secara aman lewat lease. Harga dari sumber publik venue live
    (testnet dari testnet). Mode `live` penuh ditolak.
- Shadow/live_micro (B57), di daemon maupun `--inline`: pekerja papan hanya memegang pembaca pasar
  baca-saja dan koneksi `trades.db` sendiri (biaya LLM, budget, status kill switch); `.env` disaring
  ke kunci LLM/riset (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GITHUB_TOKEN`, `BRAVE_API_KEY`).
  Papan hanya boleh memakai `pipeline.live_budget_share` (bawaan `0.5`) dari budget LLM harian
  profil (R17; di live ikut `llm.live_budget_usd`/rasio ekuitas) — biaya agent dan papan satu
  ledger, sisa budget selalu untuk agent trading. Kill switch (`taos kill`, global atau venue
  profil) membuat papan berhenti mengklaim tugas dalam ≤ 5 detik; tugas yang sedang berjalan
  selesai sebagai usulan. Pekerja yang macet tidak menahan tick, guardian, kill switch, atau RPC
  (thread sendiri); saat shutdown papan menunggu paling lama 10 detik total, lalu lease pekerja
  yang macet kedaluwarsa dan tugasnya diambil alih pekerja berikutnya (dihitung satu percobaan
  gagal).
- Telegram: `/board` (hanya baca: run terbaru + status). Saat sintesis selesai, operator dengan
  `notify_level` `trades`/`all` menerima usulan berlabel **USULAN, BUKAN ORDER** (sekali per tugas).
- Keandalan: klaim memakai lease (`pipeline.lease_s`, default 600 s, minimal 300 s). Selama tugas
  berjalan, runner memperpanjang lease-nya tiap sepertiga lease (heartbeat, token lease yang sama),
  jadi panggilan LLM/child yang lambat tidak diklaim ulang dan dibayar dua kali. Perpanjangan tidak
  pernah melewati umur maksimum run (`pipeline.max_run_age_h`), dan pekerja yang lease-nya sudah
  lewat atau tugasnya dibatalkan tidak bisa memperpanjang maupun menyelesaikan. `lease_s` kini hanya
  menentukan seberapa cepat tugas milik proses yang mati diambil alih. Lease yang lewat dihitung
  sebagai percobaan gagal dan tugas kembali `ready` (sampai `max_attempts`, default 3, dengan
  backoff). Hasil hanya tercatat sekali (token lease); usulan sintesis diantrikan ke outbox dalam
  transaksi yang sama dengan penyelesaian tugasnya. Run yang masih terbuka setelah
  `pipeline.max_run_age_h` (default 24) ditutup `failed`.
- Kolam iterasi analis: `pipeline.delegate_iteration_pool` (default 40, rentang 8–400) = jumlah
  iterasi child analis papan per jendela 15 menit (satu child memakai paling banyak 8). Habis →
  tugas analis ditunda (bukan gagal) sampai jendela berikutnya. Naikkan bila template punya banyak
  analis; biaya tetap dibatasi budget LLM harian R17.
- Dashboard (`taos dashboard`) menampilkan bagian **Papan pipeline** per profil: run terbaru (nama,
  pemicu, status, umur), tugas dengan status/percobaan, pemutus yang terbuka, dan usulan sintesis
  terakhir (di-escape, berlabel USULAN, BUKAN ORDER), juga di `/api/summary.json` (`board`).
  `state.db` dibuka `mode=ro`; DB atau tabel papan yang belum ada tampil "belum ada".
- Pemutus sirkuit per jenis tugas: `pipeline.breaker_failures` kegagalan beruntun (bukan kegagalan
  permanen seperti payload salah) dalam `breaker_window_s` → tidak ada klaim baru selama
  `breaker_cooldown_s`, lalu satu tugas percobaan (half-open) yang menentukan buka/tutup. Jenis yang
  pemutusnya terbuka tidak menghalangi jenis lain. Budget LLM harian habis → tugas LLM menunggu
  (tidak dihitung gagal); slot analis penuh → tunggu 60 s. Biaya LLM tercatat di `llm_costs` (sesi
  `pipeline`) dan ikut budget R17 yang sama.
- Putaran pekerja tanpa pekerjaan hanya membaca `state.db` (tidak mengambil kunci tulis); `/board`
  membuka DB hanya-baca tanpa migrasi.

### Journal: cari dan ekspor (FR-JRN-04)

`taos journal` hanya membaca (`mode=ro` + `query_only`, busy timeout 5 detik), jadi aman
dijalankan saat layanan `taos run` hidup; tidak ada migrasi dan berkas DB tidak berubah.

```bash
# jenis: orders | fills | signals | decisions | trades | kill | notes
taos journal search -p binance-live --kind signals --symbol BTC/USDT --from 2026-11-01 --text breakout
taos journal search -p binance-live --kind trades --strategy ema-trend-4h --limit 20 --json
taos journal export -p binance-live --kind fills --from 2026-01-01 --to 2026-12-31 --out fills-2026.csv
taos journal export -p binance-live --kind fills --from 2026-01-01 --out fills.parquet   # Parquet (DuckDB)
```

- `--to` berupa tanggal ikut menyertakan hari itu; waktu ISO lengkap bersifat eksklusif. Semua
  waktu keluaran ISO-8601 UTC; harga/qty/fee teks desimal apa adanya (tanpa float/eksponen), juga
  di Parquet (semua kolom VARCHAR). Urutan kolom tetap per jenis (kontrak untuk spreadsheet/pajak).
- Teks lewat redaksi log: nilai di `.env` profil dan pola token tidak pernah keluar. `.env` dengan
  izin selain 600 membuat perintah menolak jalan (`chmod 600`). Id uuid tampil bertanda hubung.
- Berkas ekspor ditulis atomik dengan izin 600; berkas yang sudah ada tidak ditimpa tanpa `--force`.
- `--symbol`/`--strategy` ditolak untuk jenis yang tidak memilikinya (`kill`, `notes`).

### Evaluasi saat promosi (FR-EVAL-04)

`taos profile promote` kini juga mencetak tabel FR-EVAL-02 per strategi yang aktif di periode
evaluasi (paper: sejak aktivitas pertama; shadow: 7 hari terakhir), angka dari `taos report`:
return bersih setelah fee dan biaya LLM, max drawdown, Sharpe, expectancy, win rate, jumlah trade,
biaya LLM total dan per trade, plus buy & hold simbol dan periode yang sama (butuh data pasar;
`--no-baselines` untuk melewatinya).

```bash
taos profile promote -p binance-llm --script-profile binance-script
```

- Journal tidak mencatat `decision_mode`, jadi versi `script` "berdampingan" hanya dikenali dari
  profil lain (`--script-profile`) yang menjalankan strategi bernama sama dengan
  `decision_mode: script` dan punya jejaknya di journal periode itu. Tanpa itu tertulis
  **no script baseline recorded**; backtest versi script tampil sebagai perkiraan saja.
- `WARNING:` muncul bila strategi `llm_filter`/`llm_full` tidak mengalahkan versi script-nya
  setelah biaya, atau bila tidak ada baseline script tercatat. Peringatan tidak mengubah syarat
  naik mode (tidak memblokir, tidak meloloskan).

### Penurunan mode otomatis setelah kill switch berulang (PRD 9) — tidak diimplementasikan

PRD 9 mengizinkan penurunan mode otomatis (mis. `live_micro` → `shadow`) setelah kill switch
berulang, opsional. Fitur ini **sengaja tidak dibangun**:

- Tidak ada jalur turun mode yang aman di kode. `taos profile promote` hanya menaikkan mode;
  penulis baris `mode:` di `promote.py` dipakai untuk shadow → live_micro setelah konfirmasi
  operator, bukan untuk turun.
- Mode `shadow` tidak pernah mengirim order (`venues/shadow.py`), termasuk order penutup dan stop
  pengganti. Menurunkan profil yang masih punya posisi live membuat TAOS tidak bisa lagi keluar
  dari posisi itu atau memasang ulang stopnya.
- Perubahan `config.yaml` baru berlaku setelah restart (B12). Daemon yang menulis config-nya
  sendiri tidak mengubah apa pun sampai restart, sementara kill switch yang aktif sudah memblokir
  order pembuka sekarang juga (R1).

Pengganti saat ini: kill switch otomatis tetap aktif sampai operator menjalankan `taos resume`,
dan setiap kill tercatat di journal (`taos journal search -p <p> --kind kill`). Untuk turun ke
shadow, tutup posisi dulu (`taos panic`), hentikan layanan, ubah `mode:` secara manual, lalu
start lagi.

## 7. Upgrade

```bash
cd /opt/taos
git fetch && git checkout <tag-atau-commit>
uv sync --frozen --no-dev --python /usr/bin/python3
sudo install -m 644 deploy/taos-run@.service /etc/systemd/system/ && sudo systemctl daemon-reload
taos doctor --profile binance-live --live
sudo systemctl restart taos-run@binance-live
journalctl -u taos-run@binance-live -n 50
```

Migrasi journal berjalan otomatis saat start. Cadangkan dulu bila upgrade melompati banyak versi:
`sudo -u taos sqlite3 /var/lib/taos/profiles/binance-live/trades.db ".backup /var/lib/taos/trades-$(date +%F).db"`.

## 8. Pemulihan setelah listrik padam atau Pi restart

Yang terjadi otomatis:

1. Pi menyala, jaringan dan jam tersinkron, lalu systemd menjalankan `taos-run@<profil>`.
2. Startup merekonsiliasi dengan Binance. Order yang statusnya belum pasti saat mati ditanyakan
   lewat `client_order_id`: ada → diadopsi, tidak ada → kedaluwarsa. **Tidak pernah dikirim ulang.**
3. Fill yang terjadi selama mati disinkronkan, dan stop proteksi dipasang ulang bila hilang.
4. Rekonsiliasi berkala (60 detik) dan sinkron order (≤ 3 detik) berjalan lagi.

Periksa setelah Pi menyala:

```bash
systemctl status taos-run@binance-live      # active (running)
taos status --profile binance-live           # rekonsiliasi ok/dust_only, tiap posisi punya stop
journalctl -u taos-run@binance-live -b       # log sejak boot
```

Selama Pi mati, posisi dilindungi stop native di Binance. Stop jenis `STOP_LOSS_LIMIT` bisa tidak
terisi bila harga melompat melewati harga limitnya. Periksa posisi di aplikasi Binance bila Pi mati
lama saat pasar bergejolak.

## 9. Masalah umum

| Gejala | Penyebab / tindakan |
|---|---|
| `-1021` timestamp | Jam Pi belum tersinkron. `timedatectl`; tunggu NTP, lalu restart layanan. |
| `-2015` / `-1022` | Kunci salah atau tanda tangan salah. Periksa `.env` (salah ketik 0/O, spasi). |
| `api.binance.com` → `::1` | Blokir DNS ISP (bagian 2). |
| `profile ... is in use` | Profil sedang dijalankan proses lain (layanan, atau `taos run` manual). |
| Layanan restart terus | `journalctl -u taos-run@<p> -n 100`; biasanya doctor gagal atau config salah. |
| Rekonsiliasi `mismatch` | Bagian 6. |
| Kill switch `clock_drift` / `reconcile:unresolved` | Bagian 6, "Kill switch otomatis". |
| `market data: ... rest (stream down)` terus | Stream WebSocket tak terjangkau (DNS/firewall); TAOS aman di REST. Cek URL di bagian 6 "Data pasar lewat WebSocket" atau set `transport: rest`. |

## 10. Catatan uji (9 Nov 2026, Pi 5, Debian 13, profil testnet live_micro)

| Uji | Hasil |
|---|---|
| `taos doctor --profile <p> --live` dari Pi | lulus; jam meleset 49 ms, stop native tersedia |
| Layanan start (doctor → run) | `active`; strategi script berjalan tanpa kunci LLM |
| Posisi $6 dengan stop native, layanan berjalan 60 s | posisi tetap terbuka, rekonsiliasi `ok` |
| `kill -9` proses (meniru crash) | systemd menyalakan lagi (NRestarts=1), rekonsiliasi `ok`, stop utuh |
| `systemctl restart` (SIGTERM) | berhenti rapi ("Open positions keep their protective stops"), hidup lagi, `ok` |
| `taos panic --yes` lewat SSH saat layanan berjalan | diteruskan ke proses layanan; posisi ditutup, order terbuka 0 |
| `systemd-analyze verify` unit | lulus |

Belum diuji: reboot Pi sungguhan (urutan jaringan/jam saat boot) dan `systemctl enable`. Lakukan saat
Pi bebas dari pekerjaan lain: `sudo systemctl enable taos-run@<p>`, `sudo reboot`, lalu bagian 8.

## Signer Solana (F7-2)

Signer DEX berjalan sebagai unit systemd sendiri di bawah user OS khusus `taos-signer` (kunci 600
milik user itu, folder socket 750 berbagi grup dengan user agent). Langkah lengkap, unit file, dan
batas kebijakan: [`docs/signer-solana.md`](signer-solana.md). Mode user yang sama hanya untuk
pengembangan: ia tidak melindungi kunci dari proses agent yang dikompromikan. Wallet signer harus
wallet khusus berdana kecil yang hanya berisi mint terdaftar di `signer.mints`. Swap tetap mati
(`signer.allow_swap: false`) sampai pengujian mainnet diputuskan.
