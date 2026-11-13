# R2 — Kanal riset `browser`: membaca halaman ber-JavaScript, hanya-baca (B65)

Status: kontrak tahap R2. Konsep (bukan kode) dari README publik *jev-ultrafast* (MIT): agen
melihat halaman sebagai **tabel elemen bernomor** dan memilih aksi dari ruang aksi kecil yang
divalidasi; keluaran model tidak pernah menjadi selector, koordinat, atau JavaScript. Kode
jev-ultrafast **tidak dibuka**; implementasi ditulis hanya dari dokumen ini dan
`docs/06-spesifikasi-cleanroom-research.md` (R1–R21 tetap berlaku). Tanpa layanan berbayar:
browser lokal (Chromium sistem), keputusan tetap oleh LLM yang sudah ada.

## 0. Prinsip

1. **Hanya baca (R18).** Tidak ada mengetik, form, login, cookie, unggah, unduh. Aksi yang ada
   hanya: `open`, `scroll`, `follow` (ikuti tautan bernomor). Permintaan selain `GET`/`HEAD`
   dari halaman diblokir di level jaringan browser, jadi tombol yang mencoba mengirim data gagal.
2. **Allowlist host.** Dokumen utama (halaman yang dibuka/diikuti) hanya dari
   `research.browser.hosts`. Sub-sumber (skrip, gambar, XHR GET) boleh dari host publik lain,
   tetapi **alamat privat/loopback/link-local/CGNAT (100.64/10, Tailscale)/metadata** selalu
   diblokir, setelah resolusi DNS (cegah SSRF ke Pi, router, tailnet).
3. **Keluaran model hanya indeks.** `follow` menerima nomor dari tabel terakhir; URL tujuan
   diambil dari snapshot kita sendiri, divalidasi (http/https, host di allowlist), lalu dibuka
   lewat navigasi biasa. Tidak ada eval JavaScript dari model.
4. **Untrusted.** Teks halaman ditandai seperti kanal riset lain (amplop R4, `untrusted`),
   dipotong (R12), dan toolset `research` tetap tidak boleh digabung dengan `trade`, `account`,
   atau `journal`.
5. **Ramah Pi.** Mati secara default. Satu browser per proses (lock), profil sementara baru per
   sesi (dihapus setelahnya), `nice`, tenggat per aksi dan per sesi, proses dibunuh (grup
   proses) saat selesai/timeout. Tidak ada port debug yang terbuka.

## 1. Konfigurasi (`config.yaml`, operator saja)

```yaml
research:
  browser:
    enabled: false              # default mati
    hosts: []                   # mis. [www.binance.com, tokenunlocks.app]; tanpa wildcard bebas
    chromium_path: null         # null = cari chromium / chromium-browser / google-chrome
    action_timeout_s: 20        # 5..60
    session_timeout_s: 90       # 10..300
    max_text_chars: 20000       # 2000..100000
```

Host: nama domain persis, atau `*.domain.tld` (subdomain saja). Wildcard di atas public suffix
atau hosting bersama (`*.co.id`, `*.github.io`, `*.vercel.app`; daftar kecil di
`taos/config/public_suffix.py`) ditolak; host persis di domain itu tetap boleh. Validasi Pydantic;
agen/LLM tidak bisa mengubahnya (aturan #2). `taos doctor` melaporkan: kanal mati/hidup, chromium ditemukan
atau tidak, allowlist kosong.

## 2. Transport: Chrome DevTools Protocol lewat pipe

Chromium dijalankan `--headless=new --remote-debugging-pipe --user-data-dir=<tmp baru>
--no-first-run --no-default-browser-check --disable-gpu --disable-extensions
--disable-background-networking --disable-sync --mute-audio`, ditambah `--no-sandbox` HANYA bila
sandbox tidak tersedia (dicatat). Lapisan tambahan (review R2 M2): `--host-resolver-rules=MAP *
~NOTFOUND, EXCLUDE 127.0.0.1` (Chromium tidak pernah me-resolve; nama dikirim ke proxy egress),
`--disable-quic`, satu `--disable-features=` gabungan (NetworkPrediction, WebTransport,
DnsOverHttps, MediaRouter, OptimizationHints, Translate), `--no-pings`,
`--disable-domain-reliability`, `--disable-client-side-phishing-detection`, `--disable-breakpad`,
`--disable-print-preview`, `--disable-notifications`, `--no-service-autorun`,
`--force-webrtc-ip-handling-policy=disable_non_proxied_udp`. CDP lewat fd 3 (perintah) / fd 4 (balasan), pesan JSON
diakhiri NUL. Tidak membuka port TCP. Klien CDP kecil buatan sendiri (id per perintah, event
diantre, tenggat per balasan).

Penjaga jaringan: domain `Fetch` dengan pola semua request; untuk tiap `requestPaused`:
- metode bukan GET/HEAD → `failRequest(BlockedByClient)`;
- skema bukan http/https (kecuali `data:`/`blob:` sub-sumber) → blokir;
- dokumen utama (`resourceType == Document` di frame utama) host tidak di allowlist → blokir;
- host meresolusi ke alamat terlarang (§0.2) → blokir. Hanya dokumen frame utama yang di-resolve
  di sini (thread pekerja, tenggat 3 s, lewat tenggat = blokir, maks 200 nama unik per sesi);
  sub-sumber hanya dicek skema + literal IP + nama lokal, namanya di-resolve proxy egress;
- selain itu `continueRequest`. Unduhan dimatikan (`Browser.setDownloadBehavior deny`).

## 3. Snapshot dan tabel elemen

Satu `Runtime.evaluate` dengan **skrip statis milik TAOS** (string konstan di kode, bukan dari
model) mengembalikan JSON: judul, URL, teks terlihat (viewport + sedikit di bawahnya, tanpa
nav/footer tersembunyi), dan daftar tautan terlihat `{n, text, href}` (maks 80, teks ≤ 120
karakter). Tabel dirender untuk model:

```text
[1] link  Pengumuman listing baru  → www.binance.com/en/support/announcement/...
[2] link  Halaman berikutnya       → www.binance.com/en/support/announcement/...?page=2
```

Tautan ke host di luar allowlist tetap ditampilkan dengan tanda `(blocked host)` dan tidak bisa
di-`follow`.

## 4. Aksi (alat `research` kanal `browser`)

| aksi | parameter | efek |
|---|---|---|
| `open` | `url` | buka URL (host di allowlist), tunggu `load` + jeda singkat (≤ 1,5 s idle jaringan), kembalikan snapshot |
| `scroll` | `direction` (`down`/`up`) | gulir satu layar, snapshot baru |
| `follow` | `n` (int) | ikuti tautan nomor `n` dari snapshot TERAKHIR sesi ini; snapshot baru |

Sesi = satu panggilan alat bisa berisi sampai 6 langkah berurutan (`steps: [...]`), dijalankan
dalam satu browser lalu browser ditutup. Kesalahan memakai taksonomi R6 (`blocked_host`,
`bad_input`, `timeout`, `unavailable` untuk chromium tidak ada/mati).

## 5. Test

- Unit: penjaga host/alamat (termasuk 100.64/10, ::1, fd00::/8, 169.254.169.254, DNS ke privat),
  parser allowlist, render tabel, `follow` di luar jangkauan/host terblokir, transport CDP dengan
  pipe palsu (pembingkaian NUL, tenggat, event), metode non-GET diblokir.
- Integrasi (lewati bila chromium tidak ada): server HTTP lokal di 127.0.0.1 hanya bisa dipakai
  dengan izin test khusus — penjaga alamat privat diuji terpisah; halaman ber-JS yang menulis
  teks setelah load harus terbaca; form POST di halaman gagal; proses chromium tidak tersisa.
- Arsitektur: modul browser tidak mengimpor `risk/`, `oms/`, `venues/`.

## 6. Di luar lingkup

Mengetik/form/login, screenshot ke model, TypeSafe Jev atau layanan berbayar lain, menjalankan
di dashboard, browser non-headless.
