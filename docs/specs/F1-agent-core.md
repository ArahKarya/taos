# Spesifikasi F1 — Agent core

Spesifikasi mandiri untuk sesi coding F1. Cukup baca file ini dan `CLAUDE.md`. Rujukan PRD hanya
jika ada yang kurang jelas (bagian 6.1–6.3, 11.3, NFR-01/10) dan pola P1–P4, P9, P17 di
`01-spesifikasi-cleanroom.md`.

## Tujuan

Agent yang bisa bercakap dan memanggil tool dengan aman, sebelum ada logika trading: lapisan LLM
dua transport, registry tool dengan pipeline dispatch, persistensi sesi, prompt sistem beku, turn
loop berfase, dan `taos chat`.

**Di luar cakupan:** tool trading/market/account (F2), Risk Engine dan OMS (F2), kompresi konteks
dan memori (F5), sub-agent (F5), daemon + RPC dan batas biaya harian (F4), gateway (F4).

**Kriteria penerimaan fase (PRD bagian 13):** agent menjawab dan memanggil tool dummy;
persist-before-execute terbukti oleh test crash-injection; prompt sistem byte-identik selama satu
sesi.

## Struktur yang dibuat

```
src/taos/
├── llm/       # types.py, providers.py, retry.py, client.py,
│              # transports/{anthropic_messages.py, openai_chat.py}
├── tools/     # registry.py, dispatch.py, results.py, builtin/debug.py
├── core/      # session_store.py, loop.py, phases.py, budget.py, interrupt.py, stop_gate.py
├── prompt/    # builder.py, templates/ (teks identitas + aturan risiko informatif)
└── chat.py    # REPL `taos chat`
src/taos/journal/migrations/state/0002_agent_core.sql
tests/{unit,integration}/{llm,tools,core,prompt}/
```

`context/` (kompresi) **belum** dibuat. Aturan arsitektur baru: `tools/` dan `core/` tidak boleh
mengimpor transport konkret; mereka hanya memakai tipe di `llm/types.py`.

## Dependensi baru

| Paket | Lisensi | Alasan |
|---|---|---|
| `httpx>=0.27,<1` | BSD-3 | Transport HTTP ditulis sendiri (tanpa SDK vendor) agar dua format wire seragam dan bisa diuji offline dengan `httpx.MockTransport` |
| `jsonschema>=4.23,<5` | MIT | Validasi skema tool saat registrasi dan validasi argumen saat dispatch |

Dependensi turunan `httpx` mencakup `certifi` (MPL-2.0). MPL adalah copyleft lemah per file,
bukan keluarga GPL, jadi diizinkan NFR-09 dan lolos `test_dependency_licenses`; catat di PR.

Test tidak pernah memanggil jaringan. Satu smoke test opsional ke API asli hanya berjalan jika
`TAOS_LIVE_LLM_TEST=1` dan dilewati di CI.

## F1-1 Tipe LLM, profil provider, dan transport Anthropic

- **Tipe** (`llm/types.py`, semua frozen):
  - `Message` (`role`: `system/user/assistant/tool`, `content`, `tool_calls`, `tool_call_id`).
  - `ToolCall` (`id`, `name`, `arguments: Mapping`).
  - `ToolSpec` (`name`, `description`, `parameters` JSON Schema).
  - `Usage` (`input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`).
  - `NormalizedResponse` (`content`, `tool_calls`, `finish_reason`: `stop/tool_calls/length/error`,
    `reasoning?`, `usage`, `model`).
- **Profil provider** (`llm/providers.py`): data deklaratif `name`, `wire`
  (`anthropic_messages` / `openai_chat`), `base_url`, `secret_name`, `default_model`, plus hook
  opsional `context_window(model)`. Profil bawaan: `anthropic`.
- **Transport `anthropic_messages`**: konversi `Message`/`ToolSpec` ke format messages-API,
  respons dinormalkan ke `NormalizedResponse`. Prompt sistem dan daftar tool dikirim dengan
  penanda cache (`cache_control`) karena keduanya beku per sesi (FR-CORE-07).
- **Retry** (`llm/retry.py`): backoff eksponensial + jitter untuk 429, 5xx, timeout, dan putus
  koneksi; default 3 percobaan, `Retry-After` dihormati. Error 4xx lain tidak di-retry.
- Kunci API diambil lewat `Secrets.get`. Nilai kunci tidak boleh muncul di exception, log, atau
  `repr` objek transport (test).
- **Selesai jika:** test dengan `MockTransport` membuktikan konversi pesan/tool bolak-balik,
  normalisasi tool call dan usage, retry pada 429/5xx dengan `Retry-After`, tidak retry pada 400,
  dan kunci tidak bocor di error.

## F1-2 Transport OpenAI-compatible, `call_aux`, dan fallback

- **Transport `openai_chat`** (chat-completions kompatibel OpenAI), termasuk tool call dengan
  argumen JSON string yang dinormalkan menjadi mapping. Argumen yang bukan JSON valid menjadi
  `ToolCall` dengan penanda error (diteruskan ke loop sebagai hasil-error, bukan crash).
- **Config** (`llm`): tambah `base_url?`, `fallback?: {provider, model}`, dan `pricing` (map
  model → `{input_per_mtok, output_per_mtok}` bertipe `Decimal`, default kosong). Profil bawaan
  kedua: `openai_compat` dengan `secret_name = OPENAI_API_KEY` (tambahkan ke `KNOWN_SECRETS`).
- **`LlmClient`** (`llm/client.py`): `complete(messages, tools, model?)` untuk agent utama dan
  `call_aux(task, messages)` yang memetakan `task` → model lewat `llm.aux` (FR-LLM-03).
- **Fallback** (FR-LLM-05): jika provider utama tetap gagal setelah retry habis, satu percobaan ke
  `llm.fallback` (jika diset). Kejadian fallback dicatat di log WARNING.
- **Biaya:** `cost_usd = input × input_per_mtok / 1e6 + output × output_per_mtok / 1e6`
  (`Decimal`). Model tanpa entri `pricing` dicatat dengan biaya `0` dan `priced = 0`; `taos doctor`
  memberi peringatan untuk model yang dipakai tapi belum punya harga. Penegakan budget harian
  menyusul di F4.
- **Selesai jika:** test konversi dan normalisasi kedua transport untuk input yang setara
  menghasilkan `NormalizedResponse` yang setara; `call_aux` memilih model sesuai config; fallback
  terpanggil hanya setelah retry utama habis; perhitungan biaya `Decimal` teruji.

## F1-3 Registry tool dan pipeline dispatch

- **Entri tool** (FR-TOOL-01): `name`, `toolset`, `description`, `schema`, `handler`,
  `availability_check?` (hasil di-cache 30 detik), `requires_secrets`, `timeout_s` (default 30),
  `max_result_bytes` (default 16 KB), `untrusted_output` (bool, NFR-10).
- **Registrasi** (FR-TOOL-02): skema divalidasi sebagai JSON Schema (Draft 2020-12) dan harus
  bertipe `object`; nama unik global (bentrok ditolak kecuali `override=True`); nama cocok
  `^[a-z][a-z0-9_]{0,63}$`. Toolset terlarang (FR-TOOL-07) tidak bisa didaftarkan: nama yang
  diawali `config`, `risk_limit`, `kill_switch`, `secret`, `allowlist` ditolak (test).
- **Visibilitas** (FR-TOOL-03): `ToolView` dibekukan per sesi dari daftar toolset aktif; hanya tool
  di view itu yang dikirim ke model dan bisa di-dispatch.
- **Pipeline** (FR-TOOL-04), berurutan:
  1. Normalisasi: argumen divalidasi terhadap skema; gagal → hasil-error, handler tidak dipanggil.
  2. Hook pra-panggilan: daftar hook yang mengembalikan `allow` / `block(reason)`. Exception di
     hook = `block` (fail-closed).
  3. Eksekusi dengan timeout. Handler hanya menerima argumen yang dideklarasikan skema.
  4. Hook pasca-panggilan (audit); exception di sini dicatat, tidak membatalkan hasil.
  5. Sanitasi dan batas ukuran: hasil dibungkus `{"ok", "data" | "error", "untrusted"}`, disensor
     dengan `obs.logging.redact`, path home diganti `~`, dipotong ke `max_result_bytes` dengan
     penanda `"truncated": true`.
- **Error** (FR-TOOL-05): semua exception menjadi hasil-error JSON tersanitasi ≤ 2 KB, tanpa
  traceback.
- **Toolset `debug`** (tool dummy F1): `echo(text)` dan `utc_now()`. Tidak menyentuh uang, jaringan,
  atau config.
- **Selesai jika:** test untuk validasi skema saat registrasi, bentrok nama, nama terlarang,
  visibilitas per toolset, argumen tidak valid, hook `block` dan hook yang melempar exception
  (fail-closed), timeout, rahasia terdaftar tidak muncul di hasil maupun error, pemotongan ukuran.

## F1-4 Persistensi sesi (`state.db`)

- **Migrasi `state/0002_agent_core.sql`:**
  - `sessions`: tambah `profile`, `system_prompt` (teks lengkap), `system_prompt_sha256`,
    `toolsets_json`, `status` (`active/ended/interrupted`, CHECK).
  - `messages`: tambah `seq` (INTEGER, `UNIQUE (session_id, seq)`) agar urutan tidak bergantung
    pada waktu.
  - Tabel baru `tool_calls`: `id` (id dari model), `session_id`, `message_id` (pesan assistant),
    `name`, `arguments_json`, `status` (`pending/running/succeeded/failed/blocked/interrupted`,
    CHECK), `result_message_id?`, `created_at`, `started_at?`, `finished_at?`;
    `UNIQUE (session_id, id)`.
  - `model_usage`: tambah `priced` (0/1), `cache_read_tokens`, `cache_write_tokens`.
- **`SessionStore`** (`core/session_store.py`, satu-satunya penulis `state.db` di proses):
  `create_session`, `append_message`, `record_tool_intents` (menulis pesan assistant + semua
  `tool_calls` berstatus `pending` dalam **satu transaksi**), `mark_tool_running`,
  `finish_tool_call`, `record_usage` (juga menambah total di `sessions`), `load_session`.
- **Resume:** `load_session` mengembalikan riwayat pesan urut `seq`. Tool call berstatus
  `pending`/`running` (sisa crash) diberi hasil-error `interrupted: not re-executed` dan statusnya
  menjadi `interrupted`. Tool **tidak pernah** dijalankan ulang otomatis.
- **Selesai jika:** migrasi idempoten dan lulus di DB F0-B yang sudah ada; urutan `seq` terjaga;
  transaksi intent atomik (gagal di tengah → tidak ada baris parsial); resume menandai tool yatim
  tanpa mengeksekusinya.

## F1-5 Prompt sistem beku

- `prompt/builder.py` merakit prompt sekali per sesi dari tiga tingkat (P4):
  1. **Stabil:** identitas agent, prinsip "LLM mengusulkan, kode memutuskan", panduan pemakaian
     tool (teks di `prompt/templates/`).
  2. **Konteks:** profil dan mode, mata uang dasar, aturan risiko versi teks yang dirender dari
     `RiskConfig` (informatif saja; penegakan tetap di Risk Engine).
  3. **Volatil saat start:** tanggal mulai sesi (UTC, tingkat hari), daftar toolset aktif.
     Slot untuk strategi aktif dan snapshot memori disiapkan tapi kosong sampai F2/F5.
- Prompt dan SHA-256-nya disimpan di `sessions` saat sesi dibuat. Setiap panggilan model dalam sesi
  memakai **objek string yang sama**; loop memeriksa hash sebelum tiap panggilan dan gagal keras
  (bug) jika berbeda.
- Data pasar, harga, saldo, dan waktu terkini **tidak pernah** masuk prompt sistem; hanya lewat hasil
  tool atau pesan.
- Prompt tidak boleh memuat nilai rahasia (test: rahasia terdaftar tidak muncul di prompt).
- **Selesai jika:** prompt deterministik untuk input yang sama (snapshot test); hash identik di
  semua panggilan model dalam satu sesi multi-giliran dan setelah resume; tidak ada rahasia.

## F1-6 Turn loop berfase

- **Fase** (`core/phases.py`, P2/FR-CORE-01): `build_context` → `call_model` → `run_tools` →
  `stop_gate` → `finalize`. Tiap fase fungsi kecil yang menerima `LoopState` (frozen) dan
  mengembalikan `Verdict` bertipe: `Continue(state)`, `Break(state)`, atau `Return(result)`.
- **Persist-before-execute** (FR-CORE-02): `record_tool_intents` selesai di-commit sebelum handler
  tool pertama dipanggil.
- **Anggaran iterasi** (FR-CORE-03): `IterationBudget` thread-safe, default 50 per giliran
  (config `agent.max_iterations`), bisa dibagi ke sub-agent nanti. Saat habis: satu panggilan
  **grace** tanpa tool untuk merangkum, lalu giliran berakhir.
- **Interrupt** (FR-CORE-04): `InterruptFlag` (berbasis `threading.Event`) bisa diset dari thread
  lain; dicek di awal tiap iterasi dan saat menunggu respons model (panggilan model berjalan di
  thread pekerja, loop memeriksa flag tiap ≤ 200 ms). Interrupt mengakhiri giliran dengan status
  `interrupted`; tool yang sedang berjalan dibiarkan selesai lalu dicatat, tool berikutnya tidak
  dijalankan.
- **Gerbang berhenti** (FR-CORE-05): daftar checker `(state) -> Nudge | None`. `Nudge` menyuntikkan
  pesan dorongan dan loop lanjut; maksimal 3 dorongan per giliran agar tidak berputar. Checker
  "order diusulkan tapi hasilnya belum dibaca" ditambahkan di F2; F1 menguji mekanismenya dengan
  checker uji.
- **Tool call** (FR-CORE-06): nama tak dikenal atau di luar `ToolView` → hasil-error; duplikat
  (nama + argumen sama) dalam satu respons dibuang dan dicatat.
- **Selesai jika:**
  - Test crash-injection: subprocess menjalankan satu giliran dengan tool yang memanggil
    `os._exit(1)`. Setelahnya, `state.db` berisi pesan assistant dengan tool call `running`.
    Resume menandainya `interrupted` dan tidak menjalankan ulang.
  - Ada test untuk anggaran habis + grace, interrupt dari thread lain (giliran berhenti ≤ 1 detik),
    dorongan gerbang berhenti (termasuk batas 3), tool tak dikenal, dan duplikat.
  - Semua memakai provider palsu yang diskrip.

## F1-7 `taos chat`

- `taos chat --profile <nama> [--resume <session_id>] [--toolsets debug]`. REPL sederhana berbasis
  `input()`; `Ctrl-C` saat model berjalan = interrupt (bukan keluar), `Ctrl-D` / `/exit` = akhiri
  sesi.
- Startup: muat config + secrets, `configure_logging(profile.logs)`, buka `state.db`, bangun prompt,
  buat sesi; setiap giliran dibungkus `session_context(session_id)` sehingga log ditag `session_id`.
- Output: jawaban model dan ringkasan satu baris per tool call (nama + ok/error). Usage token dan
  biaya ditampilkan di akhir sesi.
- Gagal dengan pesan jelas (exit 1) jika config tidak valid atau kunci provider kosong; tidak
  pernah mencetak nilai rahasia.
- `--provider-script <file.json>` (tersembunyi, khusus test) mengganti provider dengan respons
  yang diskrip, agar E2E berjalan tanpa jaringan.
- **Selesai jika:** test E2E lewat `CliRunner` dengan provider diskrip: agent menjawab, memanggil
  `debug.echo`, menampilkan hasil; sesi tersimpan dan bisa di-`--resume` dengan prompt sistem yang
  sama byte demi byte; log memuat `session_id` dan tidak memuat rahasia.

## Kriteria penerimaan F1

- [x] CI hijau: ruff, pyright strict, pytest, test arsitektur (lisensi termasuk dependensi baru)
      (gerbang lokal 2026-11-11 di `chore/housekeeping-gaps`: ruff, ruff format, pyright strict, pytest 3667 lulus termasuk `tests/architecture/`, `test_dependency_licenses.py`).
- [x] Coverage `src/taos` ≥ 80%; `core/` dan `tools/dispatch.py` ≥ 90% (94%; 99% dan 100%,
      2026-11-11).
- [x] Agent menjawab dan memanggil tool dummy (`taos chat` E2E dengan provider diskrip)
      (`tests/integration/test_chat.py::test_chat_answers_and_calls_echo`).
- [x] Persist-before-execute terbukti oleh test crash-injection
      (`tests/integration/core/test_crash_injection.py`).
- [x] Prompt sistem byte-identik selama satu sesi, termasuk setelah resume
      (`tests/integration/core/test_loop.py::test_same_prompt_object_on_every_call`,
      `::test_prompt_drift_is_refused`, `tests/integration/test_chat.py::test_resume_uses_byte_identical_prompt`).
- [x] Rahasia tidak muncul di prompt, hasil tool, error tool, log, atau output CLI
      (`tests/unit/prompt/test_builder.py::test_registered_secrets_never_appear`,
      `tests/unit/tools/test_dispatch.py::test_registered_secret_in_result_is_redacted` dan
      `::test_handler_exception_becomes_sanitised_error`,
      `tests/integration/test_chat.py::test_logs_are_tagged_and_free_of_secrets`).
- [x] Tidak ada test yang memanggil jaringan atau menulis ke `~/.taos` (penjaga jaringan autouse `tests/conftest.py` + `tests/network_guard.py`: connect/DNS non-loopback menggagalkan test, diuji `tests/unit/test_network_guard.py`; suite penuh lulus dengan penjaga aktif; test sungguhan hanya `tests/network/` bertanda `network`, dilewati default; `TAOS_HOME`
      sementara lewat `tests/conftest.py`).

## Keputusan yang diambil saat menulis spesifikasi ini

Tidak ada di PRD atau log keputusan; boleh dikoreksi operator sebelum issue terkait dikerjakan.

1. Transport ditulis sendiri di atas `httpx`, bukan SDK vendor.
2. Tool yatim karena crash ditandai `interrupted` dan tidak dijalankan ulang (sejalan dengan
   FR-OMS-02: tidak mengirim ulang secara buta).
3. Harga model diisi operator di `llm.pricing`. Tanpa harga, biaya dicatat `0` dengan `priced = 0`
   dan doctor memberi peringatan.
4. `taos chat` di F1 berjalan in-process. Model daemon + klien RPC (P18) menyusul di F4.
