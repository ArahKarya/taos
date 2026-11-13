# A1 — Autopilot: LLM mengelola strategi sendiri, di dalam pagar kode (B66)

Status: kontrak tahap A1. Keputusan operator (13 Nov 2026): autopilot boleh bekerja di **semua
profil, termasuk uang sungguhan**, dan **LLM yang memutuskan**. Prinsip TAOS tetap: kode
deterministik memegang pagar. LLM memilih aksi dari katalog kecil; validator kode menolak apa
pun di luar pagar; eksekusi memakai jalur yang sama dengan aksi operator di web (U3–U4b).

## 0. Yang TIDAK pernah bisa dilakukan autopilot

Tidak ada aksi untuk: batas risiko, allowlist, kunci/rahasia, kill switch/panic/resume, mode
profil (promosi/demosi), `config.yaml` selain blok `autopilot.state` miliknya, venue, alamat,
penarikan, dashboard, operator. Bukan larangan di prompt: aksinya **tidak ada** di katalog dan
validator menolak nama aksi lain. Modul autopilot tidak boleh mengimpor `risk/` untuk menulis,
`oms/`, `venues/`, `settings/configwrite` (test arsitektur).

## 1. Konfigurasi (operator)

```yaml
autopilot:
  enabled: false            # default mati
  interval_minutes: 360     # 60..1440; siklus keputusan
  max_active: 3             # 1..5 strategi aktif yang boleh dikelola sekaligus
  max_actions_per_day: 5    # 1..20 (aksi yang mengubah sesuatu; backtest dihitung terpisah)
  max_backtests_per_day: 6  # 0..20
  cooldown_hours: 24        # 1..168 per strategi antara dua aksi pengubah
  stop_on_daily_loss_pct: 2 # autopilot mati bila rugi hari ini >= ini (di bawah batas risk harian)
  stop_on_drawdown_pct: 6   # autopilot mati bila drawdown >= ini (di bawah batas risk drawdown)
```

- `enabled: false → true` adalah **pelonggaran** (U4a): di profil berjalan/live ditahan 1800 s
  seperti pelonggaran lain, dengan konfirmasi ketik nama profil. `true → false` langsung.
- Angka-angka lain: memperketat = langsung, melonggarkan = ditahan (aturan U4a yang ada).
- Validasi: `stop_on_daily_loss_pct` < `risk.max_daily_loss_pct`, `stop_on_drawdown_pct` <
  `risk.max_drawdown_pct` (nama field mengikuti skema risk yang ada).

## 2. Siklus (job scheduler `autopilot`, di daemon)

1. **Pra-syarat** (gagal → siklus dilewati, dicatat; gagal kesehatan → autopilot MATI):
   kill switch off; rekonsiliasi terakhir ok/dust_only; tidak ada fee tx tertunda; rugi hari ini
   < `stop_on_daily_loss_pct`; drawdown < `stop_on_drawdown_pct`; budget LLM tersisa.
   "Mati" = menulis `state: halted` + alasan (state.db), notifikasi Telegram, audit. Menyalakan
   lagi hanya oleh operator.
2. **Bukti** (hanya data TAOS sendiri, tanpa teks web/RSS/memori agen): daftar strategi
   (nama, status, spesifikasi terstruktur hasil parse SKILL.md — bukan teks bebas body), metrik
   journal per strategi 30/180 hari, signifikansi live Q1 (`all`, `recent`, trials), hasil
   backtest/walk-forward terakhir per strategi (ringkasan + significance), keputusan autopilot
   sebelumnya (20 terakhir), mode profil, batas risiko (baca saja), sisa kuota aksi hari ini.
   Teks dari strategi buatan agen (`created_by: agent`) hanya field terstruktur.
3. **Keputusan LLM**: model utama profil, satu panggilan, keluaran **JSON ketat** sesuai skema:
   `{"actions": [ ... ≤ 3 ], "summary": "≤ 600 karakter"}`. Gagal parse/skema = tidak ada aksi.
4. **Validator** (kode, per aksi; aksi yang gagal dicatat `rejected` + alasan, tidak dieksekusi).
5. **Eksekusi** lewat executor yang sama dengan aksi web (actor `autopilot`, `source: autopilot`),
   audit di `ui_actions`, hasil di `autopilot_decisions`.
6. **Laporan**: ringkasan siklus ke Telegram bila ada aksi atau penolakan; harian di laporan 07:00.

## 3. Katalog aksi

| aksi | parameter | aturan validator |
|---|---|---|
| `activate` | `strategy`, `reason` | strategi ada, status `draft`/`watch`; jumlah aktif setelahnya ≤ `max_active`; venue/simbol strategi ada di allowlist profil (tidak mengubah allowlist); cooldown; kuota |
| `pause` | `strategy`, `reason` | strategi `active` → `watch`; selalu boleh (mengurangi risiko), tetap tercatat; tidak menghitung kuota bila profil sedang dalam pra-syarat gagal |
| `tune` | `strategy`, `params` (jalur titik → nilai, ≤ 4 jalur), `reason` | hanya field numerik di `signals.*`, `stop.period`, `stop.mult` (tidak boleh turun → stop tidak boleh menjauh? lihat catatan), `sizing.pct` (tidak boleh naik), tanpa `leverage`/`sides`/`symbols`/`venues`/`risk_overrides`/`decision_mode`/`schedule`/`timeframe`; nilai lolos skema Pydantic; perubahan per nilai ≤ ±50%; hasil = **versi strategi baru** lewat jalur versi U4b (aktif → staged, diaktifkan dengan sha yang sama); cooldown; kuota |
| `backtest` | `strategy`, `mode` (`run`/`walkforward`), `days` (30..365), opsional `grid` (≤ 12 kombinasi) | memakai job backtest web (U3) apa adanya; kuota `max_backtests_per_day`; trial tercatat (Q1) |
| `hold` | `reason` | tidak ada perubahan |

Catatan `stop`: `atr_stop.mult` / `pct_stop.pct` **tidak boleh naik** (stop lebih jauh = risiko
per unit lebih besar walau sizing per-risiko menyesuaikan qty; konservatif: dilarang).
Profil uang sungguhan (`live_micro`/`live`, bukan testnet): sama, **ditambah** `activate`
mensyaratkan bukti: walk-forward berstatus `strong`/`suggestive` dengan episodes ≥ 20 atas
**versi persis** yang akan diaktifkan (`result.trial.spec_sha` = sha256 teks SKILL.md sekarang)
dan selesai ≤ 30 hari lalu (konstanta kode). Tune apa pun mengubah sha, jadi bukti lama gugur.
Signifikansi live Q1 **tidak** diterima di uang sungguhan: journal tidak menyimpan versi strategi
per trade, sehingga trade live tidak bisa diikat ke teks yang diaktifkan (fail-closed). (Keputusan
tetap LLM; syarat ini pagar.)

### 3.1 Pagar tambahan (review keamanan A1)

- **Jangkar baseline (tune).** Setiap nilai yang disetel harus tetap di [0.5×, 1.5×] nilai
  baseline: versi operator terbaru di `strategy_versions` (login bukan `autopilot`, bukan
  `staged`), atau teks berkas saat autopilot pertama kali men-tune strategi itu (disimpan sekali di
  `autopilot_baselines`, migrasi 0021). Lantai mutlak: `stop.mult` ≥ 1.0 (ATR), `stop.pct` ≥ 0.5,
  `stop.period` ≥ 7. Alasan lantai: dengan sizing `risk_per_trade`, stop yang lebih dekat
  **memperbesar qty**. Field gerbang filter tidak pernah disetel: `event` `min_confidence`,
  `ttl_minutes`, `refresh_minutes`; `regime` `er_min`, `vol_min_pct`, `vol_max_pct`,
  `trend_ema`, `er_period`, `vol_lookback`.
- **TOCTOU.** sha256 teks yang divalidasi dibawa verdict dan dipakai eksekutor (`sha256` /
  `base_sha256`); berkas yang berubah sejak dibaca = `failed`, `changed_since_review`.
- **Veto operator / pin.** `pinned: true` = semua aksi ditolak (`pinned`). Strategi yang aksi
  status terakhirnya jeda/arsip oleh operator, atau berstatus `watch` tanpa jeda autopilot
  sebagai aksi status terakhir (CLI, tangan, kurator), tidak diaktifkan/di-tune
  (`operator_veto`) sampai operator membukanya. Semua tulisan status/isi strategi di satu proses
  memegang satu kunci per folder strategi.
- **Bukan tinjauan operator.** Aktivasi oleh autopilot tidak menulis pin `skill_reviews`; strategi
  buatan agen tetap butuh `taos skill activate` operator.
- **Ekuitas basi.** Snapshot PnL lebih tua dari 2 × `PNL_INTERVAL_S` = ekuitas tak diketahui (skip).
- **Angka model.** > 18 digit signifikan atau |eksponen| > 6 = bukan angka (aksi ditolak); galat
  tak terduga di validator = `bad_params`; galat tak terduga di siklus = baris `skip`
  `cycle_error` + notifikasi.
- **Penyimpanan & riwayat.** `params_json` selalu JSON valid (nilai dibatasi); pembaca menoleransi
  baris rusak (`params: {"unreadable": true}`). Riwayat di prompt hanya nama strategi yang dikenal
  dan kode `detail` daftar-putih (lainnya `other`).
- **Per eksekusi.** Kill switch/panic/rekonsiliasi diperiksa ulang sebelum setiap eksekusi; gagal =
  sisa aksi `skipped` (`health_changed`). Penolakan eksekutor dicatat `failed` (terhitung kuota dan
  cooldown). Eksekutor hanya menyimpan langkah yang diizinkan (pause/save/activate/backtest/
  backtest-cancel/daemon-restart).
- **Config.** Blok `autopilot` di config.yaml dibaca ulang tiap siklus; hanya bagian yang lebih
  ketat berlaku tanpa restart (`enabled: false` = state `off`).
- **Tanpa Telegram.** Halt dicatat WARNING di log; `taos doctor` memberi peringatan bila autopilot
  menyala tanpa `gateway.telegram.allowed_user_ids`.

## 4. Penyimpanan (state.db migrasi `0020_autopilot.sql`)

- `autopilot_state(profile PRIMARY KEY, state TEXT CHECK in ('off','on','halted'), reason, since)`.
- `autopilot_decisions(id, cycle_id, at, action, strategy, params_json, reason, verdict
  CHECK in ('applied','rejected','skipped','failed'), detail, llm_model, prompt_sha)`.
Append-only; dashboard membaca `mode=ro`.

## 5. Web (U-layar)

- Layar Pengaturan: blok `autopilot` (toggle + angka) dengan label **BERBAHAYA** dan penjelasan
  pagar; mengikuti alur setelan U4a (staged untuk pelonggaran).
- Panel **Autopilot** (di layar Strategi atau Sistem): status (off/on/halted + alasan), siklus
  berikutnya, kuota hari ini, tabel keputusan (terbaru dulu), tombol **Matikan** (langsung,
  konfirmasi ketik), tombol **Jalankan siklus sekarang** (§5.3; nonaktif + alasan bila tidak
  boleh), tidak ada tombol "jalankan semua" dan tidak ada tombol menyalakan.
- API baca: `GET /api/v1/profiles/{p}/autopilot` → `{state, reason, since, next_cycle_at,
  quota: {actions_used, actions_max, backtests_used, backtests_max}, run_now: {allowed, code,
  available_at}, decisions: [...≤50]}`; aksi `autopilot-off` dan `autopilot-run-now` lewat
  `ui.action` (U3).

### 5.1 Bentuk (implementasi backend, fixture `tests/fixtures/ui_api/a1/`)

`GET /api/v1/profiles/{p}/autopilot` (envelope U1, hanya baca, state.db `mode=ro`):

- `state`: `off` | `on` | `halted`; belum pernah jalan = `off` dengan `since: null`.
- `reason`: teks (disensor), mis. `enabled in config.yaml`, `kill_switch: kill switch active: ...`,
  `turned off from the web by <login>`, `disabled in config.yaml (autopilot.enabled: false)`.
- `since`: ISO UTC `Z` atau `null`. `next_cycle_at`: ISO UTC dari `scheduler_jobs` job
  `autopilot`, hanya bila `state = on`, selain itu `null`.
- `quota`: bilangan bulat; hari = hari WIB; `actions_used` = `activate`/`pause`/`tune` yang
  `applied` atau `failed`; `backtests_used` = `backtest` yang `applied` atau `failed`.
- `decisions` (≤ 50, terbaru dulu): `{id: int, cycle_id, at, action, strategy|null,
  params|null, reason|null, verdict, detail|null}`. `action` = aksi katalog, atau baris sistem
  `skip` (siklus dilewati), `halt`, `off`, `invalid_output` (JSON model ditolak), `restart`
(restart daemon terkendali, lihat §5.2), `run_now` (operator meminta siklus, §5.3). `params`:
  tune = `{"<jalur>": angka}` (desimal sebagai teks, int sebagai angka), backtest =
  `{mode, days, grid?}`, lainnya `{}`/`null`. `verdict`: `applied` | `rejected` | `skipped` |
  `failed`. `reason` = alasan dari model (disensor); `detail` = `kode: penjelasan` dari validator
  atau eksekutor (mis. `no_evidence: ...`, `strategy-activate: activated`).

Aksi `POST .../actions/autopilot-off` (`ui.action`, kelas `control`, body
`{idempotency_key, confirm: <profil>}`): hasil `result_code` `turned_off` | `already_off`,
`result: {state: "off", previous, since, reason}`. Tanpa `confirm` yang cocok = 400
`confirm_mismatch`. Menyalakan TIDAK ada sebagai aksi: lewat setelan U4a (`autopilot.enabled`,
field baru bagian `autopilot`, arah `true_loosens` = `true` melonggarkan).

### 5.2 Restart terkendali (berlaku tanpa operator)

`activate` dan `tune` yang mengaktifkan versi baru berlaku setelah restart (U4b
`restart_required`); `pause` berlaku langsung (hook status runner). Di akhir siklus, bila ≥ 1 aksi
`applied` yang hasil eksekutornya `restart_required: true`, siklus meminta SATU restart lewat
eksekutor web `daemon-restart` U4a yang sama (exit 75, systemd `RestartForceExitStatus=75`,
`guard.startable`, audit `ui_actions` + `settings_changes` actor `autopilot`), sesudah semua
keputusan tercatat, lalu menulis baris sistem `restart` (`applied` / `rejected` mis.
`not_supervised` / `skipped` + `detail`). Pagar: satu per siklus; tidak saat kill switch/panic
aktif atau kesehatan tak terbaca; tidak bila restart autopilot `applied` < 30 menit lalu
(`autopilot_decisions`, bertahan lintas restart); tidak bila state bukan `on`. Sesudah restart tidak
ada siklus segera: slot sudah di-claim dan `next_run_at` sudah maju satu interval. Daemon tanpa aksi
web: `taos run` merakit eksekutor `daemon-restart` yang sama untuk autopilot. Ringkasan Telegram
siklus menyebut restart. Laporan 07:00 memuat baris `Autopilot: <state> · last 24 h: N applied,
N rejected, N failed, N invalid model output, N daemon restart` (tanpa baris bila autopilot tak
pernah dipakai dan `off`).

### 5.3 Siklus sekarang (operator)

Aksi web `autopilot-run-now` (`ui.action`, kelas `control`, body `{idempotency_key, confirm:
<profil>}`, tanpa parameter lain; hanya operator, audit `ui_actions` seperti `autopilot-off`) dan
CLI `taos autopilot run-now --profile P`. Satu-satunya tulisan: `scheduler_jobs.next_run_at` job
`autopilot` = sekarang (`schedule` tetap) + baris sistem `run_now` `applied` (`cycle_id`
`web-<action_id>` / `cli-<waktu>`), cek dan tulis dalam satu transaksi. Tidak memanggil LLM dan
tidak mengeksekusi apa pun: penjadwal daemon menjalankan siklus pada tick berikutnya dengan SEMUA
pagar §2 (state dibaca ulang, pra-syarat, kuota, cooldown, satu backtest per siklus, halt), lalu
memajukan jadwal ke slot interval biasa. Tidak menyentuh state, config, atau batas apa pun, jadi
`off`/`halted` tidak pernah dinyalakan ulang; baris `run_now` tidak memakai kuota/cooldown dan
tidak masuk riwayat keputusan untuk prompt. Eksekutor autopilot tidak memegang aksi ini. Batasan:
bila daemon mati, permintaan baru dijalankan saat daemon hidup lagi (dalam jendela catch-up);
bila slot interval biasa jatuh di antara permintaan dan tick, slot itu yang berjalan.
Ditolak (409 `refused`, CLI exit 1) dengan `result_code`: `autopilot_not_on` (state bukan `on`),
`not_scheduled` (daemon belum menjadwalkan job), `cycle_running` (baris `scheduler_runs`
`running` < 1 jam), `too_soon` (siklus dimulai atau `run_now` diterima < `RUN_NOW_GAP` = 10 menit
lalu). Hasil: `result_code` `requested`, `result: {next_cycle_at}`. `GET autopilot` memuat
`run_now: {allowed, code|null, available_at|null}` dari pagar yang sama (dashboard menonaktifkan
tombol dengan alasan itu).

### 5.4 Mode pengembangan (`autopilot.dev_mode`)

Permintaan operator (13 Nov 2026): kuota dan jam menghambat pengembangan di testnet. Dengan
`dev_mode: true`, kuota aksi/backtest harian, cooldown per strategi, blok ulang backtest gagal,
dan jeda run-now 10 menit tidak berlaku, dan `interval_minutes` boleh 5..59. Yang TETAP berlaku:
Risk Engine, kill switch, halt rugi harian/drawdown, satu slot backtest, siklus yang sedang
berjalan tidak ditumpuk, gerbang bukti uang sungguhan, dan pagar restart. Loader menolak
`dev_mode` di profil uang sungguhan (live/live_micro bukan testnet) dan `interval_minutes` < 60
tanpa `dev_mode`; validator juga mengabaikan `dev_mode` bila `real_money` (berlapis). Menyalakan
= pelonggaran (restart; ditunda lewat web), mematikan berlaku tanpa restart. Bukti:
`autopilot.dev_mode` dan `*_left_today: null`; `GET autopilot` memuat `dev_mode`.

## 6. Test wajib

- Validator: setiap aksi terlarang (nama tak dikenal, tune sizing naik, tune leverage/sides/
  symbols/risk_overrides, stop mult naik, > max_active, cooldown, kuota, strategi tak ada,
  real-money activate tanpa bukti) ditolak; JSON rusak = tidak ada aksi.
- Pra-syarat: kill switch / rekonsiliasi error / rugi harian / drawdown → halted + notifikasi.
- Prompt: bukti tidak memuat teks riset/RSS/memori; body SKILL.md tidak dikirim.
- Eksekusi lewat executor web (audit actor `autopilot`), versi strategi untuk tune.
- Test arsitektur: autopilot tidak mengimpor oms/venues/settings.configwrite.
- Bukti sabotase untuk tiap pagar.
