# U2 — Control-room read API, screens Logs, Audit, Strategi, Riset & Pipeline, Agent

Status: contract for stage U2 (decision B59). **Still read-only**: no endpoint changes state, no
new RPC method exists (U2 needs none), every database is opened `mode=ro` + `query_only`, log
files are opened read-only and never created, truncated, or rotated by the dashboard.

Everything in `docs/specs/U1-ui-api.md` §1 (envelope, error codes, value formats, pagination,
profile isolation) and §2 (authentication) applies unchanged. Realistic example responses live in
`tests/fixtures/ui_api/u2/*.json` (one per endpoint) and `stream_logs.txt`; the test suite checks
that the real handlers return the same shape (same keys, same JSON types; `null` matches any type;
the objects `fields`, `params`, `risk_overrides`, `counts`, `tool_calls` have dynamic keys).

All paths are relative to `/api/v1`; `{p}` is a visible profile (unknown or forbidden = `404
not_found`, identical body). Free text that comes from logs, journal or files passes through the
server redaction (`safe_text`: registered secrets, URL credentials, bearer tokens, long
key-looking strings, `/bot<token>` paths, secret query parameters and `NAME=value` assignments of
secret-named keys become `***`; absolute paths shrink to their file name) **before** it leaves the
process. Render free text as text, never as HTML/Markdown-to-HTML without sanitising; links from
research sources are displayed as text only (no `href`).

## 1. Logs (live)

### Where the logs come from

`taos run` writes its own log files in the profile: `<profile>/logs/taos.log` (INFO and above of
every `taos.*` logger, rotated at 10 MiB, 5 backups `taos.log.1` … `taos.log.5`), plus
`errors.log` (WARNING+, a subset) and `trades.log` (`taos.trades`, a subset). Lines are already
redacted by the writer. The dashboard runs as the same unix user `taos` (unit
`taos-dashboard@.service`, `ReadWritePaths=/var/lib/taos`), so it can read these files **without
any new privilege**. journald (stdout/stderr of the systemd units) is **not** used: reading it
needs the `systemd-journal` group or `ProtectKernelLogs`/sandbox changes, and everything a
`taos.*` logger emits is already in `taos.log`. Consequence: output that bypasses Python logging
(a crash before logging is configured, systemd's own messages) is only in
`journalctl -u taos-run@<p>`; the UI should say so in a footnote.

Only `taos.log` and its backups are read (the other two files are subsets: use `level=` and
`source=` instead). The format is
`<YYYY-MM-DD HH:MM:SS,mmm> <LEVEL> <logger> [<session>] <message>`; lines that do not start with a
timestamp (tracebacks) belong to the record above them and arrive in `detail`.

### `GET /profiles/{p}/logs?level=&source=&q=&cursor=&limit=`

Newest first. Fixture: `logs.json`.

| param | rule |
|---|---|
| `level` | minimum level: `debug|info|warning|error|critical` (records at or above it); default all |
| `source` | logger prefix, `[a-z0-9_.]{1,64}`: `taos.oms` matches `taos.oms` and `taos.oms.*` |
| `q` | case-insensitive substring of the **redacted** message/detail, 1..100 printable chars |
| `limit` | 1..200, default 100 |
| `cursor` | from `meta.next_cursor`; bound to the same `level`/`source`/`q` (`bad_cursor` otherwise) |

Items:

| key | type | notes |
|---|---|---|
| `id` | string | stable per record (`<file id>-<byte offset>`), use as list key only |
| `ts` | timestamp or null | the writer's local time converted to UTC (dashboard and daemon share the host clock/zone); null when the line has no parseable timestamp |
| `level` | string or null | `DEBUG|INFO|WARNING|ERROR|CRITICAL`, null for an unparseable line |
| `logger` | string or null | e.g. `taos.oms` |
| `session` | string or null | agent session id; `-` in the file becomes null |
| `message` | string | redacted, at most 2000 characters |
| `detail` | string or null | continuation lines (traceback), redacted, at most 4000 characters |
| `truncated` | bool | `message` or `detail` was cut |

`meta` adds: `available` (bool: `taos.log` exists; false = `taos run` never started → `data: []`),
`source` (`"file"`), `file` (`"taos.log"`), `scanned_bytes` (int), `scan_limited` (bool: the
per-request scan budget of 1 MiB was used up before `limit` matching records were found; keep
paging with `next_cursor`, which then points at where the scan stopped and may be non-null with
fewer items than `limit`), `cursor_expired` (bool: the file the cursor pointed into was rotated
away — `data` is empty, restart from the newest page). Total response text is capped at 512 KiB:
a page can end early with a `next_cursor`.

### Live tail: `GET /stream?logs={p}[&level=&source=&q=]`

The existing stream (U1 §3.17, same caps: 8 streams per server, 4 per address, `max_duration_s`,
`503 stream_busy`) gains an optional `logs` parameter. Validation happens **before** the stream
opens: an invisible/unknown profile is `404 not_found`, a bad `level`/`source`/`q` is `400
bad_request`. `hello` gains `"logs": "<p>"` (or `null` without the parameter). Besides the usual
`overview`/`heartbeat` events the stream then sends, every `interval_s`, one event when new
records were appended since the last tick:

| event | data |
|---|---|
| `log` | `{"profile": p, "lines": [<log item>...], "dropped": bool, "rotated": bool}` — `lines` are **oldest first** (append order), same item shape and redaction as `GET /logs`, filtered by the stream's `level`/`source`/`q`. At most 200 records / 256 KiB per tick; when more was appended the tail skips to the end and sends `dropped: true` (reload the page with `GET /logs` to see what was skipped). `rotated: true` = the file rotated since the last tick (the rest of the old file was read first) |

The tail starts at the end of the file (no backlog: load history with `GET /logs`).

## 2. Audit

### `GET /profiles/{p}/audit?kind=&cursor=&limit=`

One chronological feed (newest first, keyset paginated across all sources) of what an operator or
the system did. Fixture: `audit.json`. `kind` (optional) restricts to one kind below.

Item: `id` (string, unique), `at` (timestamp), `kind`, `summary_code` (**translate by this**),
`actor` (string, as recorded), `profile`, `venue` (or null), `symbol` (or null), `ref` (`{type,
id}`: what the row points at), `fields` (object, keys per kind below; decimals as strings, free
text redacted). `meta.kinds` lists the kinds this server knows; `meta.state_available` is false
when `state.db` is missing/not migrated (then the state.db kinds are simply absent).

These are **all** the audit-relevant records the journal schema has (trades migrations 0001–0013,
state 0001–0013). Nothing else is invented:

| kind | source table | summary_code | actor | fields |
|---|---|---|---|---|
| `kill_switch` | `kill_switch_events` | `loss_limit_trip` (action `on` with trigger `R15`/`R16`), else `kill_on`, `kill_off`, `panic_on`, `panic_off` (`off` = resume) | recorded actor | `scope, mode, action, trigger` |
| `tx_fee_waiver` | `tx_fee_waivers` (`taos dex waive-fee`) | `tx_fee_waived` | recorded actor | `tx_id, reason` |
| `reconciliation` | `reconciliations` | `reconciliation_mismatch` / `reconciliation_error` — **start of an episode only** (the previous reconciliation of that venue was not mismatch/error) | `system` | `status, diffs` (int) |
| `risk_config` | `risk_decisions.config_hash` | `risk_config_first_seen` — the first decision made under a risk-config hash (a config change becomes visible at the first decision after it) | `system` | `config_hash` |
| `operator_order` | `order_intents` with `origin = operator` (+ its decision/order) | `operator_order` | `operator` | `side, type, qty, reduce_only, outcome (approved|rejected|null), failed_check, order_id` |
| `guardian` | `guardian_events` (not `registered`) | `guardian_triggered`, `guardian_executed`, `guardian_failed` | `guardian` | `event, price, position_id` |
| `strategy_curation` | `strategy_curation` (state) where the status changed | `strategy_status_changed` | `curator` | `strategy, verdict, status_before, status_after, detail` |
| `strategy_review` | `skill_reviews` (state, `taos skill activate`) | `strategy_activated` — **latest activation per strategy only** (the table keeps one row per name) | `operator` | `strategy, sha256_prefix` (12 hex chars) |
| `memory_proposal` | `memory_proposals` (state) once decided | `memory_proposal_accepted`, `memory_proposal_rejected` | `operator` | `status, entry` (redacted, ≤ 300 chars) |
| `pipeline_run` | `pipeline_runs` (state) not started by the schedule | `pipeline_run_started` | `operator` (`cli`, `cli-inline`) or `webhook` | `name, trigger_kind, status` |
| `webhook_session` | `sessions` (state) with `origin = webhook` | `webhook_wake` | `webhook` | `session_id, status` |

**Not available (do not show):** promotions before U5 (since U5 they are journaled in
`promotion_events` and shown as kind `promotion`, see `U5-ui-api.md` §5; earlier ones were never
recorded and are not backfilled), strategy status edits made by hand in `SKILL.md`, config edits other than the risk
hash, the end of a reconciliation episode, Telegram commands that did not create one of the
records above, signer decisions (separate process/database, not readable by the dashboard),
earlier activations of the same strategy.

## 3. Strategi (read)

### `GET /profiles/{p}/strategies/{name}`

Fixture: `strategy_detail.json`. `{name}` must match `[a-z0-9][a-z0-9-]{0,63}` and be a strategy
that loads; otherwise `404 not_found` (a strategy that fails to load is in `strategy-errors`).

| key | notes |
|---|---|
| `name, version, description, status, pinned, created_by, decision_mode, timeframe, schedule, symbols, venues, sides, leverage` | SKILL.md frontmatter (`description` redacted) |
| `signals` | `[{type, role (trigger|filter, effective role per B52a: regime and event are always filters), params}]`; for `event`, `params.declared_role` is the role written in the file and `params.sources` = `[{channel, url}]` (URL as text) |
| `stop`, `sizing` | `{type, params}` |
| `risk_overrides` | `{key: decimal}` |
| `playbook` | `{markdown (Markdown source after the frontmatter, redacted, ≤ 32 KiB), bytes (int, full size), truncated (bool)}` — render as text or with a sanitising Markdown renderer without raw HTML |
| `review` | `{reviewed_at, matches_file (bool: the file is byte-identical to what `taos skill activate` reviewed)}` or null (never reviewed, or `state.db` unavailable) |
| `curation` | the last 10 curator evaluations, newest first: `{evaluated_at, verdict (good|bad|insufficient), status_before, status_after, detail}` |
| `last_signal` | as in U1 `strategies` |
| `backtests` | since U3: `{"persisted": true, "note_code": null or "state_unavailable", "recent": [<last 5 web backtest jobs of this strategy, item shape of U3 GET backtests>]}`. Runs started from the CLI are still only printed (or written to the CSV the operator chose) and never appear here |

Recent signals, trades and decisions of a strategy: `GET signals?strategy=<name>` (U1),
`GET trades?strategy=<name>` (U1) and `GET decisions?strategy=<name>` (**new filter in U2**, exact
strategy name; combines with `outcome=`).

### `GET /profiles/{p}/strategy-errors`

Fixture: `strategy_errors.json`. Strategy files that fail to load, ordered by folder. Not
paginated (bounded by the folders in `skills/`, at most 200 returned; `next_cursor` null). Items:
`folder` (directory name under `skills/`), `file` (`SKILL.md`), `error` (validation message,
redacted, paths shortened, ≤ 4000 chars).

## 4. Riset & Pipeline (read)

### `GET /profiles/{p}/events?strategy=&symbol=&cursor=&limit=`

Event-signal classifications (`signal_events`, B52/B52a), newest first by `classified_at`.
Fixture: `events.json`. Items: `id, strategy, symbol, bias (bullish|bearish|neutral), confidence
(decimal), classified_at, expires_at, active (bool: not yet expired at server_time), model,
cost_usd (decimal), sources ([{id, channel, url, title}], truncated to 200 chars by the writer,
redacted; **display links as text only**)`. Optional exact filters `strategy`, `symbol`. When
`state.db` does not exist: `503 unavailable`.

### `GET /profiles/{p}/research`

Research channel status. Fixture: `research.json`. Not paginated.

- `channels`: the channels the profile config builds (rss/calendar only when enabled in config;
  `web` always, search only with `research.web_search`): `name, tier (builtin|optional), actions
  (names), domains, requires_secrets / optional_secrets` (**names** of the `.env` keys, never
  values), `secrets_checked` (always `false`: the dashboard does not read `.env`, so it cannot
  tell whether keys are set — `taos doctor` can), `status` (`cooldown` = channel rate-limited,
  `paused` = some backend paused after a failure, `no_recorded_problem` = nothing recorded
  locally; this is **not** a verified "ready"), `cooldown` (`{code, until}` or null), `pauses`
  (`[{action, backend, code, until}]`). Codes: `rate_limited`, `timeout`, `upstream_error`.
- `budget`: `max_calls, window_minutes, web_search` from config.
- `state_available`: `research_state.json` exists (it only records pauses/cooldowns; **the result
  of individual fetches is not recorded** anywhere — there is no "last fetch" per channel).
- `event_feeds`: per loaded strategy with an `event` signal and per symbol: `strategy, symbol,
  last_attempt_at, last_outcome (started|ok|rejected|empty|failed|null), last_event_at,
  last_bias` from `signal_event_attempts`/`signal_events` (the only recorded fetch outcome:
  rss/calendar feeds read for an event classification). Empty without `state.db`.

LLM cost per task: unchanged U1 `GET llm-costs` (`by_task`; the pipeline's cost is task
`pipeline`).

### `GET /profiles/{p}/pipeline/runs/{run_id}`

One run with its task DAG. Fixture: `pipeline_run.json`. Unknown run = `404 not_found`; missing
`state.db` = `503 unavailable`. `data`: `id, name, trigger, trigger_kind (schedule|cli|cli-inline|
webhook|other), status, created_at, finished_at, elapsed_s (int or null: finished_at −
created_at), counts ({status: int}), cost ({per_task: false, note_code: "cost_not_per_task",
llm_task: "pipeline"}: LLM cost is recorded per profile task `pipeline`, not per board task; use
`llm-costs`), tasks` (in creation order, at most 100). Task: `id, key, kind, status, attempts,
max_attempts, depends_on (keys), tolerate_failed (bool), created_at, updated_at, finished_at,
elapsed_s (int or null; from task creation, so it includes queue time — tasks have no start
time), error (redacted, null when done), proposal` (`{text, label}` only for a finished
`synthesis` task, always labelled `"usulan, bukan order"`, ≤ 4000 chars, redacted; else null).
Results of other tasks (scan/brief payloads) are not exposed.

The run list stays U1 `GET pipeline`.

## 5. Agent (read)

### `GET /profiles/{p}/agent/sessions?origin=&cursor=&limit=`

Agent session **metadata** only (no message content, no system prompt, no tool arguments),
newest first by `started_at`. Fixture: `agent_sessions.json`. `origin` (optional):
`operator|scheduler|gateway|webhook|subagent`. Items: `id, origin, parent_id (delegation: the
parent session of a sub-agent, or null), model, status (active|ended|interrupted), strategy
(stored strategy reference or null), started_at, ended_at, input_tokens, output_tokens (ints),
cost_usd (decimal), messages (int), tool_calls ({status: int})`. Missing `state.db` = `503`.

### `GET /profiles/{p}/agent/memory`

Fixture: `agent_memory.json`. `agent_notes` and `operator_profile`: `{entries (strings, each
redacted and ≤ 500 chars, at most 100), updated_at, truncated (bool)}` (empty entries and
`updated_at: null` when nothing was stored); `proposals.pending` (int, operator-profile proposals
waiting for a decision); `last_review` (`{at, trades, status, detail}` of the last background
memory review, or null).

## 6. Migrations and RPC

- trades `0013_audit_indexes`: `reconciliations (status, at)`, `order_intents (origin,
  created_at)`, `guardian_events (at)`, `risk_decisions (config_hash, decided_at)`.
- trades `0014_reconciliation_episodes`: `reconciliations (venue, status, at)` (start of a
  mismatch episode in O(log n) per start, however long the streak).
- state `0013_ui_indexes`: `signal_events (classified_at)`, `sessions (started_at)`,
  `sessions (origin, started_at)`.

Like U1's 0012 these must be applied by `taos run` (the dashboard never migrates): after an
upgrade the dashboard answers `503 unavailable` ("not migrated yet") until the daemon restarted
once. **No RPC method was added**: everything in U2 comes from files and read-only databases.

## 7. Contract changes after the first version (commit 4a2cc9e)

- No key or type changed in any U2 fixture.
- Redaction (all endpoints, U1 included): `safe_text` additionally hides values of secret-named
  keys (`*_SECRET=...`, `"api_key": "..."`, `password: ...`, `token=...`), never leaves a
  fragment of a secret where text is cut at its length limit, and **no longer shortens the path
  part of URLs** (`https://host/a/b.xml` stays readable; standalone absolute paths are still
  shortened to the file name).
- Security review (U2 H1, M1-M5, L1-L5), no key or type change:
  - One redaction implementation (`taos.obs.redaction`) for the log writer and the dashboard;
    linear on adversarial input. The log writer now stores the strict level too, so new
    `taos.log` lines are already redacted the same way.
  - Additionally masked: values of keys named `secret*`, `*_key` variants (`access_key`,
    `signing_key`, `encryption_key`, `session_key`, `secret_key`, `x-api-key`), `passphrase`,
    `credentials`, `signature`/`sig`/`X-Amz-Signature`, prefixed `*token` (`access_token`,
    `botToken`); bare `token` only with `=` or quoted; URL-encoded (`%3D`) and HTML-escaped
    (`&#61;`) separators; quoted values up to the closing quote; `password`, `passphrase`,
    `mnemonic`, `seed`, `seed_phrase`, `private_key` without quotes up to the end of the line;
    `Authorization: Bearer|Basic|Token|ApiKey <cred>` (scheme stays visible); `ApiKey <cred>`;
    URL path segments with letters and digits (>= 8 chars) after `/v<n>/`, `/key(s)/`,
    `/token(s)/`, `/webhook(s)/`, `/api-key(s)/`; `/bot<id>%3A<token>`.
  - Accepted false positives: `seed: 42`, `credentials: <word>`, `nosig=...`, a path segment
    like `/v2/orders2024`.
  - `GET /logs`: at most 2 concurrent scans per server; beyond that `503 busy` with
    `Retry-After: 1` (same shape as the existing `busy`). `q` containing `***` never matches.
    A symlinked `logs/` directory, a symlinked or non-regular `taos.log` (e.g. a FIFO) =
    `available: false`.
  - `strategy-errors`: YAML errors are reduced to `invalid YAML at line L, column C` (no content
    snippet); a symlinked `SKILL.md`/folder or a file over 256 KiB is reported here
    (`symlinked SKILL.md or folder is refused by the dashboard`, `SKILL.md is too large ...`)
    and not loaded by any dashboard endpoint (U1 `strategies` included).
- U3 (B60): `strategies/{name}.backtests` is `{persisted: true, note_code, recent}` (web
  backtest jobs are stored in state `backtest_jobs`); audit gains kind `web_action` and
  `pipeline_run.trigger_kind`/actor `web`. See `docs/specs/U3-ui-api.md`.
