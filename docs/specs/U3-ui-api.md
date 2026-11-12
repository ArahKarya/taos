# U3 — Control-room write actions (`/api/v1/.../actions/*`)

Status: contract for stage U3 of the control-room UI (decision B60). U3 adds the **first web
write actions**. Everything in `docs/specs/U1-ui-api.md` (envelope, error codes, value formats,
pagination, profile isolation, authentication) and `docs/specs/U2-ui-api.md` still applies; this
file only adds. Realistic example responses live in `tests/fixtures/ui_api/u3/*.json` (one per
endpoint, plus `error_*.json` for refusals); the test suite checks that the real handlers return
the same shape (same keys, same JSON types; `null` matches any type; the objects `result`,
`params`, `fields`, `summary` have dynamic keys).

The two B58 prerequisites are part of U3 and land first:

1. **Privilege separation** (§1): the dashboard runs as its own unix user (`taos-dash`), cannot
   read `.env`, keys or the signer, cannot connect to the daemon's full `rpc.sock`, and talks to
   the daemon only through a second socket `rpc-ui.sock` whose handler registry is a fixed
   allowlist.
2. **Identity from Tailscale** (§2): in `dashboard.auth: tailnet` every request's peer is
   resolved through tailscaled's LocalAPI `whois`; write actions require a login listed in
   `dashboard.operators`.

**The one path to market is unchanged**: every action is executed by the DAEMON (`taos run`)
through the same functions the CLI/Telegram use. The dashboard never opens a journal for
writing, never touches the OMS, and never changes risk limits, the allowlist, keys or config.
`taos kill` from the CLI always works, whatever the web does (§7).

## 1. Privilege separation (deployment)

| item | owner:group | mode | dashboard (`taos-dash`, member of `taos-ui`) |
|---|---|---|---|
| `TAOS_HOME` (`/var/lib/taos`) | `taos:taos-ui` | `0750` | traverse + list |
| `<profile>/` | `taos:taos-ui` | `2750` (setgid: new files get group `taos-ui`) | traverse + list, **never write** |
| `.env`, signer keys, `market.duckdb`, `rpc.sock` | `taos:*` | `0600` | **no access** |
| `config.yaml`, `run.lock`, `research_state.json` | `taos:taos-ui` | `0640` | read |
| `trades.db`, `state.db` (+ `-wal`, `-shm`) | `taos:taos-ui` | `0640` | read only (see below) |
| `logs/`, `skills/`, `pipelines/` (dirs / files) | `taos:taos-ui` | `2750` / `0640` | read |
| `rpc-ui.sock` | `taos:taos-ui` | `0660` | connect (UI allowlist only) |
| `dashboard.token` (token mode only) | `taos-dash:taos-dash` | `0600` | read |

**SQLite WAL without write access.** A WAL reader normally writes the `-shm` wal-index. Giving
the dashboard write access to `-shm` would let a compromised dashboard corrupt the index the
daemon's checkpointer trusts (= indirect writes to the database), and a group-writable profile
directory would let it plant a `-wal` that the daemon replays on its next start. Both are refused.
Instead: the `-wal`/`-shm` files inherit the database file's mode (SQLite copies it, `0640`), the
dashboard opens `mode=ro` and SQLite (≥ 3.22) reads through a read-only `-shm` with a private
heap wal-index — reads stay consistent and see the daemon's commits. When the daemon is stopped
SQLite deletes `-wal`/`-shm` on close; a read-only reader then cannot initialise WAL, so the
dashboard retries with `immutable=1` **only when no `-wal` file exists** (the database is
quiescent). Tested in `tests/integration/dashboard/test_privsep_sqlite.py`.

The daemon keeps these modes itself: when the profile directory has the setgid bit (i.e. it was
provisioned) `taos run`, logging rotation, the curator, strategy pause and the research state
writer create/keep the shared files at `0640`/`2750`; otherwise everything stays `0600`/`0700`
as before (unprovisioned single-user installs are unchanged).

The dashboard **refuses all write actions unless it is privilege-separated**: it checks (cached
60 s) that it runs as a uid different from the profile directory owner, that opening `.env`
fails with a permission error, and that it has no write permission on `rpc.sock`. If any check
fails, `session.can_act` is `false` with `act_reason: "not_privilege_separated"` (reads keep
working).

Provisioning: `deploy/provision-dashboard-user.sh` (idempotent, root, never reads or edits `.env`
contents or keys), unit `deploy/taos-dashboard@.service` (`User=taos-dash`,
`SupplementaryGroups=taos-ui`, `ReadOnlyPaths=/var/lib/taos`, `InaccessiblePaths=` for `.env`,
`rpc.sock` and `market.duckdb`, still `IPAddressDeny=any` + loopback/Tailscale only). Checks:
`taos doctor --profile <p>` (static permission evaluation for the dashboard user) and
`sudo -u taos-dash TAOS_HOME=/var/lib/taos taos dashboard-check-access --profile <p>` (real attempts;
`sudo` drops `TAOS_HOME`, so pass it explicitly). See the runbook.

### 1.1 The UI socket `<profile>/rpc-ui.sock`

Served by `taos run` next to `rpc.sock` with its **own** connection limit (4), so web traffic can
never take a slot of `rpc.sock` (`taos kill`/`panic`/`status` keep 8 slots). Same line protocol
as `rpc.sock`. The handler registry is exactly:

| method | kind | notes |
|---|---|---|
| `market`, `candles` | read | unchanged from U1 §5 |
| `ui.hello` | read | `{version, methods}`: lets the dashboard detect an old daemon |
| `ui.action` | write | one entry point for every action of §4 (`action`, `profile`, `identity`, `idempotency_key`, `params`); the daemon re-validates everything |
| `ui.refusal` | audit only | appends one refused-action audit row (rate limited) |

Anything else (`kill`, `panic`, `resume`, `reconcile`, `status`, ...) answers
`unknown method`. There is no method that changes config, limits, the allowlist or keys
(strategy edits/activation arrived in U4b as `ui.action` names, see `U4-strategy-api.md`). The daemon additionally re-checks the identity against
**its own** config (`dashboard.auth == tailnet`, login in `dashboard.operators`, node in
`dashboard.operator_nodes` when set), the typed confirmation, the reason, and the idempotency
key: a compromised dashboard can at most trigger the U3 actions below, never more.

**Old daemon fallback.** No `rpc-ui.sock` (daemon from before U3, or daemon down): the dashboard
stays read-only for writes (`actions.available: false`, `reason: "daemon_no_ui_socket"` when
`rpc.sock` exists, `"daemon_down"` otherwise) and `market`/`candles` answer `503 unavailable`
with that reason. The dashboard never falls back to `rpc.sock`.

## 2. Identity

### 2.1 Tailscale `whois`

In `tailnet` mode the dashboard asks tailscaled's LocalAPI for every request's TCP peer:

```
GET /localapi/v0/whois?addr=<peer ip>:<peer port> HTTP/1.1
Host: local-tailscaled.sock
```

over the unix socket `dashboard.tailscale_socket` (default `/var/run/tailscale/tailscaled.sock`),
timeout 1 s, response ≤ 64 KiB. From the JSON answer it keeps `UserProfile.LoginName`,
`UserProfile.DisplayName`, `Node.ComputedName` (else `Node.Name` without the MagicDNS suffix),
`Node.StableID` and `Node.Tags`. Results are cached per peer IP for 30 s (failures for 5 s);
an action request never uses an entry older than 10 s. Lookups run outside the cache lock (one
in-flight lookup per peer IP; other IPs are not blocked). The LocalAPI socket is trusted only if
it is a real socket (not a symlink) owned by uid 0; otherwise `identity_unavailable`.
Any failure (socket missing, timeout, non-200, bad JSON, missing login) = no identity = **no
writes** (fail closed); reads keep the U1 rules (peer address + `allowed_peers`).

Rules for `can_act`:

| condition | `can_act` | `act_reason` |
|---|---|---|
| `dashboard.auth: token` | false | `token_mode` (writes are disabled in token mode in U3; no override) |
| peer is loopback or equals the dashboard socket's own local address (a process on the Pi; also with `trust_loopback`; whois is not asked) | false | `local_peer` |
| dashboard not privilege-separated (§1) | false | `not_privilege_separated` |
| whois failed | false | `identity_unavailable` |
| node has tags (tagged device: no human login) | false | `tagged_node` |
| `dashboard.operators` empty | false | `no_operators_configured` |
| login not in `dashboard.operators` | false | `not_operator` |
| `dashboard.operator_nodes` set and node id not in it | false | `node_not_allowed` |
| otherwise | true | `null` |

### 2.2 `GET /api/v1/session` (extended)

Adds three keys (fixture `u3/session.json`):

| key | type | notes |
|---|---|---|
| `identity` | object or null | `{login, display_name, node, node_id, tags (string[]), source: "tailscale_whois"}`; null in token mode or when whois failed |
| `can_act` | bool | see 2.1 |
| `act_reason` | string or null | code from 2.1; translate by code |

### 2.3 `GET /api/v1/profiles/{p}/actions`

What this session may do on this profile right now (fixture `u3/actions.json`). Not paginated.

| key | type | notes |
|---|---|---|
| `available` | bool | `can_act` and the daemon's UI socket answers |
| `reason` | string or null | `act_reason` from 2.1, or `daemon_no_ui_socket` / `daemon_down` / `daemon_actions_off` (the daemon's own config does not enable web actions: it needs `dashboard.auth: tailnet` and `dashboard.operators`) |
| `identity` | object or null | as in `session` |
| `daemon` | object | `{ui_socket (bool), version (string or null)}` |
| `actions` | object[] | every U3 action: `{name, confirm (bool: typed confirmation required), reason_required (bool), rate_limit: {limit (int), window_s (int)}}` |
| `chat` | object | `{available (bool), reason (null or code)}` from the daemon (`chat_unavailable` when the daemon has no operator desk) |

## 3. Common rules for every action

`POST /api/v1/profiles/{p}/actions/<name>` — names: `kill`, `panic`, `resume`, `strategy-pause`,
`strategy-unpause`, `pipeline-run`, `backtest`, `backtest-cancel`, `memory-accept`,
`memory-reject`, `chat`, `chat-new`. Any other name is `404 not_found`. In this order:

1. Host allowlist, `Sec-Fetch-Site: cross-site` refusal, tailnet peer rules (unchanged, U1).
2. Profile served by this dashboard (else `404 not_found`, identical to U1). In **token mode**
   every action answers `403 token_mode` here (not audited: there is no identity).
3. **`Origin`** must be present and equal the request's own origin (scheme + `Host`);
   `Sec-Fetch-Site`, when sent, must be `same-origin`. Else `403 forbidden`.
4. **`X-TAOS-Action: 1`** header required (a custom header forces a CORS preflight, so no
   simple cross-site form/fetch can send it). Else `403 missing_action_header`.
5. **`Content-Type: application/json`**, `Content-Length` required, body ≤ 8192 bytes, a JSON
   object. Else `415 unsupported_media_type` / `413 payload_too_large` / `400 bad_request`.
6. Action name known (else `404 not_found`) and **identity** (§2) with `can_act` (else `403`
   with `code` = the `act_reason`, e.g. `not_operator`, `identity_unavailable`,
   `not_privilege_separated`).
7. **Rate limit** per identity login and action class (else `429 rate_limited`, `Retry-After`):

   | class | actions | limit |
   |---|---|---|
   | `emergency` | kill, panic, resume | 6 / 60 s |
   | `control` | strategy-pause, strategy-unpause, pipeline-run, memory-accept/reject, chat-new, backtest-cancel | 20 / 60 s |
   | `chat` | chat | 10 / 60 s |
   | `backtest` | backtest | 6 / 3600 s |

   The daemon applies a second limiter at twice these numbers.
8. **Body validation** (server-side, same schema in dashboard and daemon; unknown keys are
   refused with `400 bad_request`): `idempotency_key` required, `[A-Za-z0-9_-]{16,64}` (the UI
   uses a fresh random key per user intent and re-sends the same key on retry). Dangerous
   actions require **`confirm` equal to the profile name** (`400 confirm_mismatch`), `resume` a
   non-empty `reason` ≤ 500 chars without control characters (`400 reason_required`).
   `backtest` with `mode: "sweep"` is `400 mode_not_allowed`.
9. The request goes to the daemon over `rpc-ui.sock` (`ui.action`). Daemon down / no UI socket:
   `503 daemon_unavailable` / `503 daemon_no_ui_socket`; another action of this profile still
   running in the dashboard: `409 busy`. The daemon re-checks identity (its own config), body,
   confirmation and rate limit; its refusals use the same codes.

**Idempotency.** The daemon stores every action under `(login, idempotency_key)`. The same key
with the same action and parameters returns the stored outcome again with `replayed: true` and
the same `action_id` (nothing is executed twice). The same key with different parameters:
`409 idempotency_conflict`. A key whose first request is still executing: `409 in_progress`.

**Audit.** Every request that passes step 2 writes one audit row, for success **and** refusal
(refusals of steps 3–8 through `ui.refusal`). Refusal rows are budgeted per (origin, peer,
login) per hour — 30 for refusals decided by the dashboard, 120 for refusals decided by the
daemon, so a flood from one peer never hides another peer's refusals or the daemon's own; beyond
the budget one aggregate row per key per hour (`result_code: "refusals_suppressed"`, summary code
`web_action_refusals_suppressed`, `detail: "suppressed N refusals from peer ... (login ...)"`) is
kept up to date instead of dropping silently. The rows appear in the U2 Audit feed as kind
`web_action` (§5). Actions that
already have their own journal record (kill switch events, pipeline runs, memory decisions)
produce that record too, with actor `operator:web:<login>` / trigger `web:<action_id>`.

**Response** (fixture per action, e.g. `u3/action_kill.json`):

```json
{ "ok": true,
  "data": { "action_id": "a-3f9c...", "status": "done", "result_code": "kill_on",
            "replayed": false, "result": { "...": "..." } },
  "meta": { "api_version": "1", "server_time": "..." } }
```

`status`: `done` (executed), `accepted` (started; follow it with the read endpoint named in §4),
`refused` (a rule refused it; nothing changed). A refusal by the daemon's rules is HTTP `409`
with `ok: false` and `error: {code: "refused", message, action_id, result_code}`; translate by
`result_code`. Other errors: `{ok: false, error: {code, message}}` (fixtures `u3/error_*.json`); errors decided by the daemon
also carry `action_id` (the audit row).

New error codes (in addition to U1 §1.2):

| HTTP | `code` | when |
|---|---|---|
| 403 | `missing_action_header` | no `X-TAOS-Action: 1` |
| 403 | `token_mode`, `local_peer`, `not_privilege_separated`, `identity_unavailable`, `tagged_node`, `no_operators_configured`, `not_operator`, `node_not_allowed` | §2.1 |
| 400 | `confirm_mismatch` | `confirm` missing or not the profile name |
| 400 | `reason_required` | `reason` missing/empty/too long |
| 409 | `idempotency_conflict`, `in_progress` | see Idempotency |
| 409 | `busy` | another action of this profile is still in flight from this dashboard |
| 400 | `mode_not_allowed` | backtest `sweep` (CLI-only) |
| 409 | `refused` | a daemon rule refused the action (`result_code` says which) |
| 503 | `daemon_unavailable`, `daemon_no_ui_socket` | daemon down / older daemon |

## 4. Actions

`{p}` = profile. Body keys besides `idempotency_key`. "CLI" = the exact function reused.

### 4.1 Kill — `POST actions/kill`

Body: `confirm` (profile name), `venue` (string, optional; omitted = global). CLI:
`KillSwitchStore.activate(mode="kill", trigger="operator")` + `enforce` under the OMS lock (the
daemon `kill` RPC / Telegram `/kill` path), plus interrupting a running agent turn. Actor
`operator:web:<login>`. `result_code`: `kill_on`. `result`: `{scope, venue, cancelled (int)}`.
Refusal: `unknown_venue`.

### 4.2 Panic — `POST actions/panic`

Body: `confirm`, `venue` (optional). CLI: the daemon `panic` path (kill + close positions through
`oms.panic.enforce`). `result_code`: `panic_on`. `result`: `{scope, venue, cancelled, closed,
remaining_positions}` (ints). Positions that could not be closed stay open with their stops; the
UI must show `remaining_positions` > 0 prominently.

### 4.3 Resume — `POST actions/resume`

Body: `confirm`, `reason` (required, ≤ 500), `venue` (optional; omitted = global **and every
venue**, exactly like `taos resume --yes`). CLI: `operator.resume_in`. **Loss limits (R15/R16)
follow the CLI rule exactly**: the CLI does not refuse a resume of a loss-limit kill, and neither
does the web; after any operator resume (actor `operator:...`, the web's actor included) the
automatic R15/R16 kill is not re-armed until 00:00 WIB, while the Risk Engine keeps rejecting
opening orders that breach R15/R16. The response reports the loss-limit context so the UI can
warn: `result`: `{scope, venue, previous: {global, venues}, loss_limit_trip (bool: the cleared
kill was set by R15/R16), still_active: {global, venues}}`. `result_code`: `resumed` (or
`nothing_to_resume` with status `done` when nothing was on). Refusal: `unknown_venue`.

### 4.4 Strategy pause / un-pause

The project's existing "pause" notion is the status `watch`: a `watch` strategy is evaluated but
never opens positions (exits and stops keep working). Pausing reduces risk; un-pausing restores
the status the web pause replaced.

- `POST actions/strategy-pause`, body `strategy` (name `[a-z0-9][a-z0-9-]{0,63}`). Only an
  `active` strategy can be paused (`not_active` otherwise). The `SKILL.md` status line becomes
  `watch` (atomic replace, file mode kept, same writer the curator uses; an operator-reviewed
  agent strategy keeps its review), the running scheduler is told at once, and the pause is
  recorded. `result_code`: `paused`. `result`: `{strategy, status_before: "active",
  status_after: "watch", sha256}` (sha256 of the file after the pause).
- `POST actions/strategy-unpause`, body `strategy`, `confirm`. Only a strategy whose **latest
  web pause** is still in effect (file status still `watch`) is restored to `active`
  (`not_paused` otherwise — e.g. the curator moved it, or it was never paused from the web),
  and only when the file's sha256 still equals the one recorded at web-pause time
  (`file_changed` otherwise: the web never activates content edited since). `result_code`:
  `unpaused`.

Activation of drafts, editing and archiving: U4b (`docs/specs/U4-strategy-api.md`). Since U4b
`strategy-unpause` is also refused (`not_paused`) when a U4 write of that strategy happened after
the web pause.

### 4.5 Pipeline run — `POST actions/pipeline-run`

Body: `pipeline` (name of a pipeline **configured** under `scheduler.pipelines` with
`pipeline.enabled`). CLI/webhook path: `enqueue_pipeline` with trigger `web:<action_id>`
(dedupe: one run per action; a run of the same pipeline that is still `running` refuses with
`pipeline_running`). LLM work respects the board budget/live share exactly as other runs.
`status`: `accepted`, `result_code`: `queued`, `result`: `{run_id}`. Follow it with U2 `GET
pipeline/runs/{run_id}`. Refusals: `unknown_pipeline`, `pipeline_disabled`, `pipeline_running`,
`template_error`.

### 4.6 Backtest jobs

- `POST actions/backtest`, body: `strategy`, `mode` (`run` | `walkforward`; `sweep` is refused:
  in-sample optimisation is CLI-only), `from`, `to` (`YYYY-MM-DD`), optional `fee_bps`,
  `slippage_bps` (decimal strings), for `walkforward` also `train`, `test` (e.g. `90d`), optional
  `step`, `holdout`, `grid` (≤ 4 entries `path=v1,v2`). The daemon runs `taos backtest run|
  walkforward ... --json` as a child process (same CLI code; it never writes the journal; at
  most it fills the closed-candle cache, in memory while the daemon holds `market.duckdb`), at
  most **one job at a time per profile** (`job_running` otherwise), `nice 10`, CPU limit 900 s,
  wall-clock limit 1200 s, data (heap) limit 1.5 GiB (`RLIMIT_DATA`;
  `RLIMIT_AS` crashes DuckDB), stdout ≤ 256 KiB / stderr ≤
  64 KiB read incrementally. Limits are set by a fresh interpreter that then execs the CLI (no
  `preexec_fn` in the daemon). **Span caps:** `to - from` ≤ 365 days, `from` within the last 3
  years, `to` not in the future (`400 span_too_large` / `bad_request`), and at most 60 000
  candles (strategy timeframe + 1 h ATR series, per symbol; daemon refusal `span_too_large`).
  Public-API history pages in the child are paced at 2 per second and capped at 300 pages, so
  the Pi's IP is not rate-limited by the exchange. `status`: `accepted`, `result_code`:
  `queued`, `result`: `{job_id}`.
- `POST actions/backtest-cancel`, body `job_id`: stops a queued/running job (SIGTERM, SIGKILL after 5 s). `result_code`: `cancelled` or
  `not_running`.
- `GET /profiles/{p}/backtests?strategy=&cursor=&limit=` (fixture `u3/backtests.json`), newest
  first: `{id, strategy, mode, status (queued|running|done|failed|cancelled|timeout|interrupted),
  params, requested_by (login), node, created_at, started_at, finished_at, elapsed_s, summary,
  error}`. `summary` = headline numbers from the result as strings (`net_return_pct`,
  `max_drawdown_pct`, `sharpe`, `trades`, `win_rate_pct`; from `metrics` for `run`, from
  `out_of_sample` for `walkforward`; keys may be missing), or null.
- `GET /profiles/{p}/backtests/{job_id}` (fixture `u3/backtest.json`): the item plus `result`
  (the CLI's `--json` output, money as strings, or null).
- `GET strategies/{name}` (U2) now has `backtests: {persisted: true, note_code: null, recent:
  [<last 5 items of this strategy>]}`.

Jobs that were queued/running when the daemon stopped are marked `interrupted` at the next start.

### 4.7 Memory proposals (operator profile)

- `GET /profiles/{p}/agent/memory/proposals` (fixture `u3/memory_proposals.json`): pending
  operator-profile proposals `{id, entry (redacted, ≤ 500), check, created_at}`. `check` is the
  content check code of the exact stored text (the Telegram `/memory accept <id> <code>` code).
- `POST actions/memory-accept`, body `proposal_id` (int), `check` (from the list: proves the
  operator saw this exact text). CLI: `MemoryStore.accept(id, check)`. `result_code`: `accepted`.
- `POST actions/memory-reject`, body `proposal_id`. CLI: `MemoryStore.reject`. `result_code`:
  `rejected`.

Refusal: `proposal_not_pending`, `check_mismatch`.

### 4.8 Operator chat

**Web chat = operator chat, with its own toolsets.** It is the same `AgentDesk` the Telegram
operator uses (same queue of 3, same "busy" rule, same daily LLM budget, same background memory
review, interrupted by kill/panic), but web turns run an agent built from
`dashboard.chat_toolsets` (default `market, account, journal, memory`) **intersected with**
`gateway.telegram.toolsets` — the web never exceeds Telegram. `delegate` and `skill` are refused
by the config for web chat; `trade` only with `dashboard.chat_allow_trade: true` (and then orders
the agent proposes still go only through RiskEngine → OMS). Refusal `chat_trade_tools_disabled`
is the second layer. Each web login has its own
conversation (one agent session per login, like one per Telegram chat).

- `POST actions/chat`, body `text` (1..4000 chars). `status`: `accepted`, `result_code`:
  `queued`, `result`: `{turn_id}`. Refusals: `chat_unavailable` (no LLM/desk in the daemon),
  `agent_busy`, `llm_budget` (message says which).
- `POST actions/chat-new` (no extra body): next message starts a new session. `result_code`:
  `reset`.
- `GET /profiles/{p}/chat/turns/{turn_id}?wait=<0..25>` (fixture `u3/chat_turn.json`): long-poll;
  answers as soon as the turn is finished or after `wait` seconds: `{id, status
  (pending|done|failed), login, node, prompt, reply (null while pending), session_id,
  created_at, finished_at}`. Text is redacted (`safe_text`).
- `GET /profiles/{p}/chat/turns?cursor=&limit=` (fixture `u3/chat_turns.json`): history of web
  turns of **this login** (operators do not read each other's chats), newest first.

Replies arrive whole (the agent loop does not stream tokens); long-poll instead of SSE keeps the
stream caps of U1 untouched.

### 4.9 Deliberately CLI-only in U3

| action | why |
|---|---|
| `taos dex waive-fee` | B56 review H1c: only with `taos run` **stopped**. The web acts through the running daemon, so the same rule can never be satisfied; reimplementing it inside the daemon would change the reviewed rule. |
| strategy activation (`taos skill activate`), edits, archiving | U4 (review of the exact file content) |
| `taos profile promote`, `taos baseline --accept`, config/limit/allowlist/key changes | rule #2: no tool changes risk limits, allowlist, keys or config |
| `taos board run --inline`, `taos board cancel` | inline runs need a foreground process; cancel is not needed for safety (U4) |
| backtest `sweep` / grids on a single period | in-sample optimisation (B48): not a performance estimate |
| `taos dex resolve`, `taos signer*`, `taos init`, `taos doctor` | need keys/signer or a shell |

## 5. Audit (U2 extension)

New audit kind `web_action` from state table `ui_actions` (fixture `u3/audit_web_action.json`):

| summary_code | when |
|---|---|
| `web_action_done` | status `done` or `accepted` |
| `web_action_refused` | refused (by the dashboard checks of §3 or a daemon rule) |
| `web_action_failed` | the daemon raised an error |

`actor` = `web:<login>` (`web:-` when no identity), `fields`: `{action, result_code, login,
node, node_id, peer, detail}` (`detail` redacted, ≤ 300 chars). `ref` = `{type: "ui_action", id:
<action_id>}`. `pipeline_run` rows started from the web have `actor: "web"` and `trigger_kind:
"web"`. `meta.kinds` includes `web_action`.

## 6. Migrations

- state `0014_ui_actions`: `ui_actions` (one row per action/refusal, unique `(login,
  idempotency_key)` for executed actions), `backtest_jobs`, `web_chat_turns`, indexes for the
  audit feed and the per-strategy backtest list.

Applied by `taos run` (the dashboard never migrates); before that the new read endpoints answer
`503 unavailable` ("not migrated yet").

## 7. When the web misbehaves

`taos kill --profile <p>` (and `panic`, `resume --yes`) from a shell on the Pi always works: it
writes the journal first and uses `rpc.sock`, which the web cannot reach or exhaust. To cut the
web off entirely: `sudo systemctl stop taos-dashboard@<p>` (actions stop at once; the daemon is
unaffected), or empty `dashboard.operators` and restart the dashboard (reads stay).

## 8. Contract changes after the first version (commit 7edb5f5)

- `taos dashboard check-access` is spelled `taos dashboard-check-access`.
- Review fixes: unit `InaccessiblePaths` under `profiles/%i`; web chat toolsets
  (`chat_toolsets`, `chat_allow_trade`, `chat_trade_tools_disabled`); refusal budget per
  peer/login with aggregate rows; backtest span/candle caps and paced pages (`span_too_large`);
  un-pause needs the pause-time sha256 (`file_changed`, pause/unpause `result.sha256`); ASCII-only
  digits in the schema; retention: `ui_actions`, `web_chat_turns`, finished `backtest_jobs` older
  than 180 days are deleted at daemon start (so idempotency keys replay for 180 days).
- Step order in §3: profile check first, token mode refused there without audit.
- Daemon-decided errors carry `error.action_id` (`error_idempotency_conflict.json`).
- New codes: `actions.reason: "daemon_actions_off"`, error `409 busy`.
- U1 `session` (both modes) gains `identity`, `can_act`, `act_reason` (U1 fixtures updated);
  U2 `strategies/{name}.backtests` is now `{persisted: true, note_code, recent}`
  (`note_code: "state_unavailable"` when state.db cannot be read; U2 fixture updated).
- U4a (B61, `docs/specs/U4-settings-api.md`): the operator actions `settings-apply`,
  `settings-cancel`, `secret-set`, `secret-unset`, `daemon-restart` join the §3 pipeline (rate
  classes `settings`, `secrets`, `restart`), the UI socket allowlist gains the read method
  `ui.config` (running config hash + secret booleans), and config/key changes in §4.9 are no
  longer CLI-only for the operator (agents/tools/chat still cannot).
- U4b (B62): `actions` lists `strategy-save`, `strategy-create`, `strategy-activate`,
  `strategy-archive`, `strategy-restore`; `strategy-save` accepts bodies up to 64 KiB; `backtest`
  accepts optional `version_id`; new error code `400 too_large`.
