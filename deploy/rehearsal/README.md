# Gladi bersih Linux ("Pi palsu" di Docker)

Tujuan: membuktikan perilaku Linux-only dari control room U3 (B60) **di Mac**, sebelum Pi
disentuh. Container meniru Pi: Debian 13 (trixie) arm64, Python 3.13 sistem di
`/usr/bin/python3`, **systemd 257 sebagai PID 1**, TAOS di `/opt/taos` dengan
`uv sync --frozen --no-dev --python /usr/bin/python3`, data di `/var/lib/taos/profiles/<nama>`,
unit asli `deploy/taos-run@.service` dan `deploy/taos-dashboard@.service` lengkap dengan sandbox-nya.

## Perintah (dijalankan orkestrator sebelum deploy ke Pi)

```bash
cd <repo>   # cabang yang akan dideploy, sudah di-commit
deploy/rehearsal/run.sh
```

Exit 0 = semua cek PASS. Lama: ~12-15 menit (build image pertama +2 menit; berikutnya dari cache).
Hasil: tabel PASS/FAIL di akhir, detail di `.rehearsal-out/` (`results.jsonl`, `pytest.log`,
`journal.log` semua unit TAOS).

Opsi: `--worktree` (uji perubahan yang belum di-commit), `--ref <ref>`, `--keep` (container
tetap hidup: `docker exec -it taos-rehearsal bash`), `--skip-suite` (tanpa test suite penuh,
~6 menit), `--stable-seconds N` (bawaan 120).

Syarat: Docker Desktop berjalan (arm64, ±4 GB RAM cukup). Internet hanya dibutuhkan untuk build
image pertama (debian:trixie, uv, semua wheel `uv.lock` + hatchling masuk cache uv di image).
Container berjalan dengan `--network none`: tidak ada satu paket pun ke internet saat runtime.

## Isi container

| bagian | cara |
|---|---|
| systemd 257 PID 1 | `--privileged --cgroupns=private`, cgroup v2; unit asli dengan semua direktif sandbox |
| kode | `git archive <sha>` → `/opt/taos` (pemilik `admin`), `uv sync --frozen --no-dev` (UV_OFFLINE, cache image) |
| user | `taos` (runbook §3), `taos-dash` + grup `taos-ui` dari `deploy/provision-dashboard-user.sh`, `admin` (admin Pi, non-root lain) |
| profil | `binance-testnet` (paper spot Binance, nama sama dengan Pi) dan `hl-perps-paper` (paper perps Hyperliquid, contoh runbook); satu strategi script aktif tiap profil; `scheduler.pipelines: scan-brief` |
| dashboard | `auth: tailnet`, `bind: 100.100.1.1`, `port: 8443`, TLS self-signed, `operators: [test@example.com]`, `allowed_hosts: [pi.tail-rehearsal.ts.net]` identik di kedua profil |
| tailnet palsu | veth bernama `tailscale0` (100.100.1.1/32) ↔ netns `tailnet-client` dengan 100.101.1.2 (operator), .3 (bukan operator), .4 (node bertag), 192.168.77.2 (bukan tailnet) |
| tailscaled palsu | `rehearsal-tailscaled.service`: socket unix root `/var/run/tailscale/tailscaled.sock`, hanya `GET /localapi/v0/whois`, bentuk jawaban Pi (`Node`/`UserProfile`/`CapMap`) |
| pasar palsu | `rehearsal-market.service`: REST publik Binance + `/info` Hyperliquid di 127.0.0.1:443; `/etc/hosts` mengarahkan `data-api.binance.vision`/`api.hyperliquid.xyz` ke sana, CA gladi ditambahkan ke bundle certifi venv. Config profil memakai URL bawaan. |

Urutan `image/setup.sh` = urutan runbook: install → `taos init` → config → `taos-run@` start
(migrasi) → **stop** → provisi U3 → TLS `chown taos-dash` + folder 755 → restart `taos-run@` →
satu `taos-dashboard@binance-testnet` yang melayani kedua profil (drop-in, lihat di bawah).

## Yang dicek (`image/checks*.py`)

- **Test suite penuh di Linux** (`uv run pytest -q -n auto`, venv dev terpisah di
  `/home/admin/taos-test`, user non-root) + test yang dilewati di macOS (netif ioctl, prctl /
  SO_PEERCRED signer, rlimit + DuckDB, SQLite privsep) harus benar-benar jalan.
- `sudo -u taos-dash TAOS_HOME=/var/lib/taos taos dashboard-check-access` semua ok; `taos doctor`
  `dashboard:privsep` ok dan `dashboard:tls` tidak gagal; perintah lama tanpa `TAOS_HOME` memberi
  error yang jelas.
- `taos-dash`: tidak bisa baca `.env`, ditolak di `rpc.sock`, bisa `ui.hello` di `rpc-ui.sock`
  (dan `status` = unknown method); `admin` ditolak di `rpc-ui.sock`.
- Sandbox proses dashboard yang hidup (`nsenter` ke namespace-nya): `.env`/`rpc.sock` kedua profil
  tidak terjangkau, `/var/lib/taos` read-only, CapEff 0, NoNewPrivs, seccomp; user/grup proses.
- HTTPS dari operator: `/app/`, `session` (tailnet, identitas, `can_act`), penjaga permintaan
  (header, Origin, konfirmasi, alasan, sweep), kill → audit → replay idempoten → resume,
  pause/un-pause strategi (berkas tetap 0640), pipeline-run, job backtest anak sampai `done`
  (dan job kedua ditolak), usulan memori accept/reject (seed lewat `MemoryStore`), chat web ditolak
  bersih tanpa kunci LLM (daemon tetap hidup). Untuk kedua profil.
- U4a/U4b/U5 (profil pertama, paper): `settings-apply` pengetatan `risk.max_order_pct` (ditulis
  0640, `pending.json`, ulang dengan `base_hash` lama = `stale_base`), `secret-set`/`secret-unset`
  `GITHUB_TOKEN` (nilai tidak pernah di respons, journal, atau `logs/*.log`; `.env` 0600; bentuk
  salah ditolak), `strategy-save` strategi aktif = versi staged (berkas tetap) lalu
  `strategy-activate` (berkas berisi edit, 0640), `GET promotion` (paper: checklist terevaluasi,
  berikutnya shadow di profil baru), `daemon-restart` dari web (exit 75 → systemd, penanda
  dikonfirmasi, `restart_required` false), **review M3**: pengetatan web yang valid lalu folder
  `logs/` dibuat tidak bisa ditulis (doctor gagal = kegagalan sementara, bukan isi berkas) dan
  `systemctl restart`: ≥ 2 percobaan systemd gagal, pengetatan TETAP, tanpa `config_rolled_back`
  baru, daemon hidup lagi setelah izin dipulihkan; lalu **guard anti-brick**: config rusak yang ditulis
  penulis setelan web (`write_config(web=True)`) ditolak `daemon-restart` (`config_invalid`) dan
  dipulihkan `taos config-recover` saat `systemctl restart` (daemon tetap hidup, `recovery` dan
  Audit `config_rolled_back`).
- Bukan operator / node bertag: baca 200, ke-26 aksi 403 `not_operator`/`tagged_node`, penolakan
  tercatat di audit. 192.168.77.2: tanpa jawaban (IPAddressDeny). Alamat Pi sendiri: koneksi
  ditutup tanpa jawaban (cek peer di aplikasi).
- Rotasi log di bawah hardening `taos-run@` (UMask 0077, RestrictSUIDSGID, ProtectSystem) tetap
  0640 `taos-ui` dan terbaca `taos-dash`; mode berkas profil setelah restart daemon.
- WAL: dashboard membaca saat daemon menulis; daemon dihentikan → tanpa `-wal`, overview dan audit
  tetap terbaca (fallback `immutable`), `actions.reason = daemon_down`.
- **Kanal browser (B65)**: satu sesi Chromium (`apt install chromium`, dipasang saat build image)
  lewat `systemd-run --wait --pipe` dengan properti sandbox yang DISALIN dari
  `taos-run@.service` (User=taos, NoNewPrivileges, ProtectSystem=strict, PrivateTmp,
  RestrictAddressFamilies, ...). Halaman palsu ber-JavaScript disajikan dari netns
  `tailnet-client` di 192.168.77.2 (non-loopback, bukan publik); izin test hanya untuk titik akhir
  itu (`browser_session.py`, tidak bisa lewat config). Dibuktikan: teks hasil JS terbaca, grup proses
  Chromium hilang dan profil sementara terhapus sesudahnya, tidak ada socket TCP LISTEN milik
  Chromium (CDP lewat pipe), gambar/WebSocket ke port lain alamat yang sama tidak pernah sampai,
  tidak ada proses chromium tersisa; memori puncak dicatat (informasi).
- Semua layanan hidup 120 s tanpa traceback, tiap layanan di-restart sekali dan kembali, nol
  traceback di journal semua unit TAOS sejak boot dan di `logs/*.log`.

## Yang TIDAK dicakup (dan kenapa)

- **Tailscale sungguhan**: `tailscaled` palsu hanya menjawab `whois`; tidak ada WireGuard, ACL,
  MagicDNS, sertifikat `tailscale cert`. Bentuk jawaban `whois` mengikuti Pi, tapi bila versi
  tailscaled Pi berubah, gladi tidak akan tahu.
- **U4/U5 di luar jalur di atas**: tunda pelonggaran 30 menit (hanya live/live_micro),
  `settings-cancel`, `strategy-create/archive/restore`, backtest `version_id`, dan promosi
  `promote`/`promote-commit`/`demote` (butuh profil shadow dengan venue; di sini paper saja)
  tidak dijalankan; semuanya diuji di test suite.
- **Bursa sungguhan dan mode shadow/live_micro**: kedua profil paper dengan pasar palsu
  (harga sintetis). `binance-testnet` di Pi adalah profil testnet ber-kunci; jalur venue live,
  rekonsiliasi akun, stop native, dan `taos doctor --live` tidak diuji di sini.
- **LLM**: tanpa kunci. Chat web hanya diuji menolak dengan bersih; tugas analis/sintesis
  pipeline tetap `ready` (hanya `market_scan` yang dikerjakan). Desk operator dengan LLM tidak diuji.
- **Kernel dan perangkat keras Pi**: kernel LinuxKit Docker Desktop (bukan kernel Raspberry Pi),
  8 CPU/4 GB, tanpa reboot sungguhan, tanpa jam/NTP (`time-sync.target` tercapai tanpa sinkron).
- **Certbot/ACME**: sertifikat self-signed dibuat langsung; hook `deploy/acme/*.sh` tidak dijalankan.
- **Telegram, webhook, signer Solana, DEX**: tidak dikonfigurasi.
- Direktif unit yang ada namun tidak diuji secara terpisah dengan serangan nyata: `ProtectKernel*`,
  `ProtectClock`, `ProtectHostname`, `ProtectProc=invisible`, `ProcSubset=pid`,
  `MemoryDenyWriteExecute`, `SystemCallFilter=@system-service`, `RestrictNamespaces`,
  `PrivateDevices`, `PrivateTmp`, `RemoveIPC`. Semuanya AKTIF (unit asli jalan di systemd 257
  dan proses hidup normal di bawahnya), tetapi gladi hanya membuktikan "tidak merusak", bukan
  "memblokir". `IPAddressDeny/Allow`, `InaccessiblePaths`, `ReadOnlyPaths`, `RestrictSUIDSGID`,
  `NoNewPrivileges`, `CapabilityBoundingSet=` dan user/grup dibuktikan memblokir. Unit tidak
  memakai `AmbientCapabilities` (port 8443 tidak butuh `CAP_NET_BIND_SERVICE`; drop-in port 443
  di runbook tidak diuji).

## Penyimpangan dari Pi (khusus gladi)

- `UV_OFFLINE=1` saat `uv sync` (cache dari image) dan CA gladi di bundle certifi `/opt/taos/.venv`.
- `/etc/hosts` mengarahkan host data pasar publik ke pasar palsu lokal.
- Drop-in `taos-dashboard@binance-testnet.service.d/profiles.conf` (satu dashboard untuk dua
  profil). **Ini juga yang harus dilakukan di Pi** bila dua profil memakai `bind`/`port` yang
  sama: dua instance `taos-dashboard@` bentrok ("Address already in use"); lihat runbook U3.
