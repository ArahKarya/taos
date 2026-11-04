# TAOS — Trading Agent Operating System

Framework Python untuk agent AI (LLM) yang men-trading aset crypto secara otonom, dengan Risk Engine
deterministik yang tidak bisa dilewati agent. Arsitektur agent-nya dibangun ulang secara
**clean-room** dari pola desain Hermes Agent (Nous Research). Repo ini tidak memuat kode Hermes.

**Status: F1 Agent core selesai. Berikutnya F2 Trading paper** ([issues](../../issues), [milestones](../../milestones)).

## Menjalankan

Butuh Python ≥ 3.12 dan [uv](https://docs.astral.sh/uv/).

```bash
uv sync                          # pasang dependensi
uv run taos init demo            # buat profil di ~/.taos/profiles/demo (atau $TAOS_HOME)
# isi ANTHROPIC_API_KEY di ~/.taos/profiles/demo/.env (izin file tetap 600),
# dan (opsional) harga model di llm.pricing pada config.yaml
uv run taos doctor --profile demo
uv run taos chat --profile demo  # sesi agent interaktif; /exit untuk keluar
uv run taos chat --profile demo --resume <session_id>
```

Saat ini agent hanya punya toolset `debug` (`echo`, `utc_now`); tool pasar dan trading datang di F2.
Provider OpenAI-compatible: set `llm.provider: openai_compat` (+ `llm.base_url` bila perlu) dan
`OPENAI_API_KEY` di `.env`.

## Dokumen

| File | Isi |
|---|---|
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
Hermes Agent ke repo ini.
