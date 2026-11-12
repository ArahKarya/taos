# Spesifikasi F8 — Papan pipeline multi-agent (P15)

Ringkasan untuk sesi coding yang menyentuh `src/taos/pipeline/` atau `src/taos/board_scope.py`.
Keputusan: B49 (papan, hanya usulan) dan B57 (papan di shadow/live). Panduan operator:
`docs/runbook-pi.md`, bagian "Papan pipeline multi-agent (F8, B49)".

## Inti (B49)

- Papan tugas di `state.db` (migrasi `0010_pipeline`): run, tugas, DAG dependensi, lease klaim +
  heartbeat, pemutus sirkuit per jenis tugas, hasil tercatat sekali (token lease).
- Jenis tugas: `market_scan` (deterministik), `analyst_brief` (Delegator B31, toolset `market` /
  `research` saja), `synthesis` (LLM tanpa tool → teks "USULAN, BUKAN ORDER").
- **Papan hanya menghasilkan analisis/usulan.** Order tetap hanya lewat RiskEngine → OMS. Pekerja
  papan tidak pernah memegang toolset trade/akun/journal/memori/delegasi/skill
  (`FORBIDDEN_TOOLSETS`); `AnalystBriefHandler` menolak Delegator yang bisa merakitnya, dan
  `tests/architecture/test_layering.py` melarang `pipeline/` mengimpor venue, risk, OMS, dan tool
  trading.
- Budget LLM harian (R17) yang sama dengan agent: tugas LLM tidak diklaim saat budget habis.

## Papan di shadow/live_micro (B57)

Paper tidak berubah: pekerja dirakit dari runtime paper (`pipeline.wiring.board_handlers`).

Di `shadow` dan `live_micro` pekerja dirakit dari `BoardScope` (`src/taos/board_scope.py`):

| Dipegang pekerja | Tidak pernah dipegang |
|---|---|
| pembaca pasar baca-saja (`runtime.market` di daemon; `BoardMarket` atas sumber publik di `--inline`) | `Oms`, `RiskEngine`, venue/adapter bursa, klien CCXT, signer |
| koneksi `trades.db` sendiri: ledger `llm_costs`, budget, status kill switch, qty yang disaring dari kueri riset | `TradingRuntime`, `StopGuardian`, `TradingContext` |
| `Secrets` yang disaring ke `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GITHUB_TOKEN`, `BRAVE_API_KEY` | kunci venue, token bot Telegram, URL heartbeat, rahasia webhook |

Gerbang:

1. **Budget bagian papan.** Papan berhenti mengklaim tugas LLM (dan Delegator/sintesis menunda)
   saat biaya LLM hari ini — agent + papan, satu ledger — mencapai
   `pipeline.live_budget_share` (bawaan 0.5, rentang (0, 1]) x budget harian profil
   (`RiskLimits.llm_budget`: `research_budget_usd` di shadow/live_micro; rasio ekuitas atau
   `llm.live_budget_usd` di live). Sisa budget selalu tersedia untuk agent trading.
2. **Kill switch.** Kill switch global atau venue profil aktif → runner tidak mengklaim tugas apa
   pun (`BoardRunner(pause=...)`); gagal membaca status = jeda (fail-closed). Tugas yang sedang
   berjalan selesai sebagai usulan.
3. **Isolasi macet/crash.** Tiap tugas di thread daemon sendiri; papan tidak berbagi lock dengan
   OMS. `BoardRunner.close` memakai satu tenggat bersama (10 s) untuk semua pekerja; pekerja yang
   masih macet ditinggal dan lease-nya kedaluwarsa. Konkurensi tetap `pipeline.workers` (1–4).

`taos board run <nama> --inline` di shadow/live_micro:

- opt-in `pipeline.inline_live: true` (bawaan `false` → ditolak, tanpa mengantrikan apa pun);
  mode `live` penuh ditolak;
- ditolak bila daemon memegang profil; **tidak** memegang lock profil selama berjalan dan tidak
  merakit runtime, sehingga daemon + stop guardian selalu bisa (re)start (alasan lama paper-only:
  lock profil di proses foreground akan menghalangi guardian di profil yang menyentuh venue
  sungguhan). Daemon yang start di tengah jalan berbagi papan lewat lease;
- harga dari `live_runtime.live_public_source` (sumber publik yang sama dengan runtime live; tanpa
  kunci).

## Test acuan

- `tests/integration/pipeline/test_live_board.py`: penjelajahan graf objek dari runner live
  (daemon dan inline) tidak menemukan objek `taos.venues`/`taos.risk`/`taos.signer`/OMS/guardian,
  klien bursa palsu, atau nilai rahasia venue; registry child hanya `market`/`research`; budget
  bagian papan; kill switch; aturan `--inline`.
- `tests/integration/pipeline/test_live_board_hang.py`: pekerja macet/crash di wiring shadow tidak
  menahan guardian, kill switch, RPC, atau shutdown `taos run`.
