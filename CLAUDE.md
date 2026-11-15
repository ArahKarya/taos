# TAOS — instruksi untuk agent coding

TAOS adalah framework Python untuk agent LLM yang men-trading crypto. Prinsipnya: **LLM mengusulkan,
kode deterministik memutuskan.**

## Cara kerja (hemat token)

- **Mulai dari `docs/HANDOFF.md`**: keadaan deploy Pi, perubahan tangan di profil, aturan operator,
  dan masalah yang diketahui (konteks lintas sesi/agent).

- Satu sesi = satu GitHub Issue. Baca issue, lalu `docs/specs/<fase>.md` untuk fase tersebut.
  **Jangan membaca `docs/PRD-TAOS.md` utuh**; buka hanya bagian yang dirujuk spesifikasi.
- Urutan: tulis test dulu (harus gagal) → implementasi minimal → refactor → commit yang menyebut
  nomor issue.
- Keputusan desain terbaru ada di `docs/04-keputusan-brainstorm.md` dan mengalahkan PRD jika
  bertentangan.

## Aturan yang tidak boleh dilanggar

1. **Clean-room.** Jangan membuka, menyalin, atau mem-parafrase kode dari proyek rujukan yang
   dikarantina (`docs/03-catatan-provenance.md`). Tulis hanya dari `docs/`.
2. **Satu jalur ke pasar.** Order hanya boleh mencapai venue lewat `RiskEngine → OMS`. Tidak ada
   tool yang mengubah batas risiko, allowlist, kill switch, kunci, atau config.
3. **Uang = `Decimal`.** Dilarang `float` untuk harga, qty, dan nilai uang. Di DB disimpan sebagai
   `TEXT`.
4. **Fail-closed.** Error, timeout, atau data basi di jalur risiko berarti order ditolak.
5. **Rahasia** hanya di `.env` profil (izin 600), diakses lewat `taos.config.secrets`. Tidak boleh
   muncul di log, error, hasil tool, atau prompt.
6. `risk/` tidak boleh mengimpor `llm/`. Objek domain immutable (dataclass `frozen` / Pydantic
   `frozen`).
7. Test tidak pernah menulis ke `~/.taos`; gunakan `TAOS_HOME` sementara. Test harus lulus
   paralel (`-n auto`): path dari `tmp_path`, port 0, socket Unix di direktori pendek unik.
8. Tidak ada dependensi GPL/LGPL/AGPL.

## Perintah

```bash
uv sync                      # pasang dependensi
uv run pytest -q -n auto     # semua test, paralel (pytest-xdist, worksteal): ~1-2 menit, serial ~6-7 menit
uv run pytest -q -n auto --cov  # + coverage; data tiap worker digabung otomatis
uv run pytest                # semua test, serial: untuk debug (urutan & output deterministik)
uv run pytest tests/unit -q  # cepat
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run taos doctor --profile <nama>
scripts/ci.sh <ref> --pr <N> # CI lokal = gerbang merge selama GitHub Actions tak tersedia
TAOS_TEST_WORKERS=0 scripts/ci.sh <ref>  # CI lokal dengan test serial (default: -n auto)
uv run python scripts/check_coverage.py  # setelah pytest --cov: risk/ dan oms/ >= 95% (NFR-05)
uv run python scripts/audit_deps.py      # pip-audit atas uv.lock (FR-SEC-06); offline = skip
```

## Peta modul

| Modul | Isi | Fase |
|---|---|---|
| `config/` | skema Pydantic, loader, secrets, validasi, profil | F0-B |
| `obs/` | logging ber-redaksi | F0-B |
| `journal/` | SQLite, migrasi, Decimal codec | F0-B |
| `core/ llm/ prompt/ context/ tools/` | agent loop, provider, prompt beku, kompresi, registry | F1 |
| `risk/ oms/ venues/ marketdata/ eval/` | Risk Engine R1–R19, OMS + stop guardian, venue, data, evaluasi | F2–F3 |
| `scheduler/ gateway/` | penjadwal, Telegram | F4 |
| `memory/ skills/ agents/` | memori, strategi komposabel, sub-agent | F5 |
| `review/` | tinjauan trade tertutup + bacaan regime pasar (hanya baca; `/trade_review`, `/market_regime`, dashboard REV/REG) | - |
| `datahub/` | Data Hub: riwayat pasar Binance (parquet per bulan, arsip + REST), `taos data`, job daemon, sumber backtest/chart (`docs/data-hub.md`) | - |
| `pipeline/` | papan tugas multi-agent (DAG, lease, pemutus sirkuit), hanya usulan | F8 |

## Gaya

- Fungsi < 50 baris, file < 800 baris, nesting ≤ 4.
- Ruff + pyright strict.
- Komentar menjelaskan *kenapa*, bukan *apa*.
- Pesan commit: `<type>: <deskripsi> (#issue)`.
