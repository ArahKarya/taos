# TAOS — Trading Agent Operating System

Framework Python untuk agent AI (LLM) yang men-trading aset crypto secara otonom, dengan Risk Engine
deterministik yang tidak bisa dilewati agent. Arsitektur agent-nya dibangun ulang secara
**clean-room** dari pola desain Hermes Agent (Nous Research). Repo ini tidak memuat kode Hermes.

**Status: F2 Trading paper selesai (2026-11-08).** Berikutnya F3 CEX live (Binance spot, shadow,
live_micro). Lihat [issues](../../issues) dan [milestones](../../milestones).

## Menjalankan

Butuh Python ≥ 3.12 dan [uv](https://docs.astral.sh/uv/). Data pasar memakai REST publik Binance
(`data-api.binance.vision`), tanpa kunci.

```bash
uv sync                                   # dependensi (+ --extra youtube untuk saluran YouTube)
uv run taos init demo                     # profil di ~/.taos/profiles/demo (atau $TAOS_HOME)
uv run taos doctor --profile demo         # pemeriksaan offline, termasuk status saluran riset
```

Di `config.yaml` profil, isi `equity_allocation` dan `risk.allowlist` (mis. `paper: [BTC/USDT]`).
Rahasia ada di `.env` profil (izin 600): `ANTHROPIC_API_KEY` untuk agent; `GITHUB_TOKEN` dan
`BRAVE_API_KEY` opsional untuk riset.

### Strategi di paper

```bash
# Uji dulu atas data historis (strategi berstatus draft pun boleh)
uv run taos backtest ema-trend-4h --profile demo --from 2025-01-01 --to 2025-07-01 [--json]

# Aktifkan: ubah `status: draft` menjadi `status: active` di skills/ema-trend-4h/SKILL.md profil
uv run taos run --profile demo            # foreground; Ctrl-C berhenti, stop proteksi tetap aktif

uv run taos report --profile demo [--strategy ema-trend-4h] [--since 2026-11-01] [--json]
```

Strategi ditulis sebagai `skills/<nama>/SKILL.md` dari pustaka sinyal bawaan (`ema_cross`,
`rsi_reversion`, `breakout`), stop (`atr_stop`, `pct_stop`), dan sizing (`risk_per_trade`,
`fixed_pct`), dengan `decision_mode` `script`, `llm_filter` (LLM hanya boleh menyetujui, menolak,
mengecilkan, atau mengetatkan stop), atau `llm_full`. Setiap order lewat Risk Engine R1–R19 dan OMS.

### Kendali darurat

```bash
uv run taos status --profile demo         # kill switch, posisi, order terbuka
uv run taos kill   --profile demo         # tolak order baru; stop tetap aktif
uv run taos panic  --profile demo         # batalkan semua order dan tutup semua posisi
uv run taos resume --profile demo         # hanya operator
```

### Agent interaktif

```bash
uv run taos chat --profile demo --toolsets market,account,trade,journal   # trading paper
uv run taos chat --profile demo --toolsets research,market                # riset hanya-baca
uv run taos chat --profile demo --resume <session_id>
```

Toolset `research` (web, GitHub, YouTube) hanya membaca sumber publik. Hasilnya ditandai untrusted,
dan toolset ini tidak bisa digabung dengan `trade`, `account`, atau `journal` dalam satu sesi.
Pencarian web bebas mati secara default (`research.web_search: true` + `BRAVE_API_KEY`).
Provider OpenAI-compatible: set `llm.provider: openai_compat` (+ `llm.base_url` bila perlu) dan
`OPENAI_API_KEY` di `.env`.

## Gerbang kualitas (CI)

Test dijalankan paralel dengan pytest-xdist (`uv run pytest -q -n auto`; `scripts/ci.sh` memakai
`-n auto` untuk langkah test kedua versi Python). Untuk men-debug test yang gagal, jalankan serial:
`uv run pytest tests/<berkas>.py -x` (tanpa `-n`) memberi urutan dan output yang deterministik, dan
`TAOS_TEST_WORKERS=0 scripts/ci.sh` menjalankan CI lokal tanpa xdist (`TAOS_TEST_WORKERS=6`
membatasi jumlah worker). Test yang lulus serial tetapi gagal paralel hampir selalu berbagi
sesuatu antar-proses (path tetap, port tetap, state modul): perbaiki isolasinya dengan `tmp_path`,
port 0, atau direktori unik dari `tempfile.mkdtemp`, jangan menandainya serial.

`scripts/ci.sh` (dan `.github/workflows/ci.yml`) gagal bila salah satu gerbang ini gagal:

| Gerbang | Requirement | Cara gagal |
|---|---|---|
| ruff, pyright strict, test arsitektur | lapisan, lisensi, no-float, clean-room, `origin` (FR-SEC-07) | lint/tipe/assert |
| Coverage per paket (`scripts/check_coverage.py`) | NFR-05: total ≥ 80%, `taos.risk` dan `taos.oms` ≥ 95% | exit 1, `coverage gate FAILED: taos.oms: 94.89% < 95% required` |
| Latensi Risk Engine (`tests/unit/risk/test_latency.py`) | NFR-04: ≤ 50 ms per intent | p95 dari 400 evaluasi ≥ 25 ms |
| Audit dependensi (`scripts/audit_deps.py`, pip-audit atas `uv.lock`) | FR-SEC-06 | exit 1 per kerentanan; offline = `skipped: offline` (lulus, kecuali `TAOS_AUDIT_REQUIRED=1`, dipakai GitHub Actions) |

## Dokumen

| File | Isi |
|---|---|
| [`docs/arsitektur/TAOS-Arsitektur-dan-Sistem.pdf`](docs/arsitektur/TAOS-Arsitektur-dan-Sistem.pdf) | **Mulai di sini untuk kolaborator**: arsitektur, modul, Risk Engine, operasi, cara ikut mengembangkan (sumber HTML di folder yang sama) |
| [`CLAUDE.md`](CLAUDE.md) | Instruksi untuk agent coding: aturan wajib, perintah, peta modul |
| [`docs/specs/`](docs/specs/) | Spesifikasi per fase untuk sesi coding (`F0B-fondasi.md`, `F1-agent-core.md`, `F2-trading-paper.md`) |
| [`docs/PRD-TAOS.md`](docs/PRD-TAOS.md) | **PRD v0.3**: requirement lengkap, Risk Engine, fase F0–F8. Acuan utama |
| [`docs/04-keputusan-brainstorm.md`](docs/04-keputusan-brainstorm.md) | Log keputusan brainstorming (B1–B16) dan topik yang masih terbuka |
| [`docs/01-spesifikasi-cleanroom.md`](docs/01-spesifikasi-cleanroom.md) | Spesifikasi clean-room: 18 pola arsitektur (P1–P18) dalam bahasa sendiri |
| [`docs/02-rancangan-taos.md`](docs/02-rancangan-taos.md) | Rancangan awal (arsip; digantikan PRD v0.3) |
| [`docs/03-catatan-provenance.md`](docs/03-catatan-provenance.md) | Asal-usul dan aturan clean-room |
| [`docs/06-spesifikasi-cleanroom-research.md`](docs/06-spesifikasi-cleanroom-research.md) | Spesifikasi clean-room toolset `research` (pola R1–R21, dari Agent-Reach) |
| [`docs/Review-dan-Jawaban-PRD-TAOS.md`](docs/Review-dan-Jawaban-PRD-TAOS.md) | Ringkasan review PRD v0.1 oleh Gemini |

Urutan prioritas jika ada konflik: `04-keputusan-brainstorm.md` (terbaru) → `PRD-TAOS.md` → dokumen lain.

## Aturan clean-room

Kode TAOS ditulis hanya dari dokumen di `docs/`. Jangan membuka, menyalin, atau mem-parafrase kode
proyek rujukan yang dikarantina ke repo ini (lihat `docs/03-catatan-provenance.md`).
