# U4a — Settings and API keys from the web (`/api/v1/.../settings`, `.../secrets`)

Status: contract for stage U4a of the control-room UI (decision B61). Everything in
`docs/specs/U1-ui-api.md`, `U2-ui-api.md` and **`U3-ui-api.md`** still applies (envelope, error
codes, value formats, identity via Tailscale `whois` + `dashboard.operators`, privilege separation,
the action pipeline of U3 §3, idempotency, audit in `ui_actions`). This file only adds.
Realistic example responses live in `tests/fixtures/ui_api/u4/settings/*.json`; the test suite
checks that the real handlers return the same shape (same keys, same JSON types; `null` matches
any type; the objects `result`, `fields`, `value`, `old`, `new` have dynamic keys / types).

**What changes compared to B46/B58/B60.** The OPERATOR (a login in `dashboard.operators`) may now
edit a curated part of `config.yaml` and set/unset the profile's API keys from the web. **Agents,
LLM tools, Telegram chat and the web chat still can never change risk limits, the allowlist, the
kill switch, keys or config** (rule #2 of CLAUDE.md): there is no tool, no RPC method on
`rpc.sock`, and no chat command for it; the only writer is the daemon's `ui.action` executor for
the four actions below, reachable only through the U3 pipeline with a whois identity.

**Who writes.** The dashboard (`taos-dash`) cannot read or write `.env` and cannot write
`config.yaml` (B60). Every write in this file is executed by the **daemon** (`taos run`, user
`taos`) through `rpc-ui.sock` `ui.action`. The dashboard only reads `config.yaml` (0640) and
`state.db` (`mode=ro`), and asks the daemon for what only the daemon may see (`ui.config`, §2.3).

## 1. Editable settings (the model)

Settings are exposed as a **structured model**, never as raw YAML. Only the fields in the table
below are editable; everything else is CLI-only (§7). Each field has a stable `path` (dotted, as in
`config.yaml`).

| section | paths | kind | direction |
|---|---|---|---|
| `capital` | `equity_allocation` | decimal (USD/quote) | higher loosens |
| `risk` | `risk.max_order_pct`, `max_asset_exposure_pct`, `max_gross_exposure_pct`, `max_gross_exposure_perp_pct`, `max_risk_per_trade_pct`, `daily_loss_pct`, `max_drawdown_pct`, `micro_asset_exposure_pct`, `max_price_deviation_pct`, `max_book_share_pct`, `emergency_slippage_pct` | decimal % | higher loosens |
| `risk` | `risk.max_micro_order_usd` (USD), `risk.max_leverage` (x) | decimal | higher loosens |
| `risk` | `risk.liquidation_atr_mult`, `risk.min_stop_atr_mult` | decimal x ATR | **lower** loosens |
| `risk` | `risk.max_price_age_s`, `stop_attach_timeout_s`, `reconcile_kill_after_s`, `max_clock_drift_s`, `max_orders_per_minute`, `max_orders_per_day` | int | higher loosens |
| `risk` | `risk.transient_cooldown_s` | int s | **lower** loosens |
| `risk` | `risk.require_stop_loss` | bool | `false` loosens |
| `allowlist` | `risk.allowlist.<venue>` (one field per configured venue) | symbols | **additions loosen, removals tighten** |
| `budget` | `llm.research_budget_usd` (USD/day), `llm.cost_ratio_monthly` (%), `pipeline.live_budget_share` (0..1) | decimal | higher loosens |
| `agent` | `agent.max_iterations`, `agent.max_output_tokens` | int | neutral |
| `notifications` | `gateway.telegram.notify_level` (enum `all` < `trades` < `errors` < `none`) | enum | **later choice loosens** (`order_loosens`, `limit_kind` `monitoring`; review L1) |
| `notifications` | `gateway.telegram.daily_summary_at` (`HH:MM` WIB) | time | neutral (the schema requires a time: the daily summary cannot be disabled here) |
| `pipeline` | `pipeline.enabled` (bool), `pipeline.workers` (int 1..4) | | neutral |
| `shutdown` | `shutdown.cancel_open_entries` | bool | `false` loosens |

`limit_kind` of a field: `risk` (risk limit / allowlist), `budget` (LLM spend limit),
`monitoring` (operator notifications; review L1) or `none`.
**Every field currently needs a daemon restart** to take effect (`apply: "restart"`): the running
daemon builds the Risk Engine, OMS, stop guardian, budgets and the journal's config hash from one
frozen config at start, and applying a subset live would run a state that matches neither the old
nor the new file. `apply` is still a per-field key so a later stage can add `"live"` fields.

`mode`, venues, keys-in-config, `dashboard.*` (identity/operators), `webhook.*`, `signer.*`,
`scheduler.*`, `marketdata.*`, `research.*`, model/provider are **not** editable (§7). Mode changes
belong to U5 (promotion).

## 2. Reads

### 2.1 `GET /api/v1/profiles/{p}/settings` (fixture `u4/settings/settings.json`)

Not paginated. Reads `config.yaml` (0640) and `state.db` (`mode=ro`) itself; asks the daemon
(`ui.config`, 2 s timeout, per request) only for the running config hash.

| key | type | notes |
|---|---|---|
| `mode` | string | current `mode` of the file (read-only here) |
| `file` | object | `{config_hash, file_hash, modified_at, valid (bool), issues: [{field, message}], comments_preserved (bool)}`. `config_hash` = the normalised hash the journal records (`taos.config.loader.config_hash`); `file_hash` = sha256 of the raw file bytes = **the `base_hash` the client sends back** (§3.1). `valid` = the file passes the same Pydantic schema + `validate_combinations` the CLI/daemon use, plus the `taos run` mode rule; `issues` otherwise (messages ≤ 300 chars). `comments_preserved` is always `false` (see §3.1 "Comments"). |
| `running` | object | `{daemon: "up" \| "down" \| "no_ui_socket", config_hash (string or null), started_at (string or null), restart_required (bool or null), mode (string or null)}`; `restart_required` = the running daemon's hash differs from the file's (null when the daemon is not answering); `mode` = the mode the daemon runs (null when it is not answering) |
| `loosen_delay_s` | int | 1800 (B61, constant in code, not configurable) |
| `delay_applies` | bool | true when a loosening would be **staged** now: exactly the daemon's rule of §3.1 step 5 (review M2), i.e. `delay_reason != null` |
| `delay_reason` | string or null | from the daemon (`ui.config`), first match: `file_mode_live` (file mode `live`/`live_micro`), `running_mode_live` (the running daemon is `live`/`live_micro`, e.g. after a demotion before the restart), `promotion_stage_open` (a U5 promotion stage to `live_micro`/`live` is open), `promotion_stage_unknown` (the stage could not be read: fail-closed); null = loosenings apply now. Daemon not answering: only the file is known (`file_mode_live` or null) |
| `sections` | object[] | `[{key, title, fields: [field]}]`, order as in §1 |
| `staged_available` | bool | false when state.db is not migrated to `0015` yet (`staged` is then `[]`) |
| `staged` | object[] | pending staged loosening changes (§3.2): `{id, path, op ("set" \| "allowlist_add"), value, old, login, action_id, created_at, due_at, remaining_s (int)}` |
| `recovery` | object or null | last automatic rollback (§5) `{at, reason, restored_backup, failed_hash}` |
| `cli_only` | string[] | top-level sections / paths that stay CLI-only (§7) |

`field`:

| key | type | notes |
|---|---|---|
| `path` | string | e.g. `risk.max_order_pct`, `risk.allowlist.binance` |
| `label` | string | short English label (UI may translate by `path`) |
| `kind` | string | `decimal` \| `int` \| `bool` \| `enum` \| `time` \| `symbols` |
| `unit` | string or null | `pct`, `usd`, `quote`, `x`, `x_atr`, `s`, `count`, `per_min`, `per_day`, `usd_per_day`, `share`, `tokens` |
| `min`, `max` | string or null | bounds as decimal strings (schema + this contract); null = none |
| `choices` | string[] or null | for `enum` |
| `description` | string | from the schema's field description (Indonesian) |
| `direction` | string | `higher_loosens` \| `lower_loosens` \| `false_loosens` \| `add_loosens` \| `order_loosens` (a later entry of `choices` loosens) \| `neutral` |
| `limit_kind` | string | `risk` \| `budget` \| `monitoring` \| `none` |
| `apply` | string | `restart` (see §1) |
| `value` | any | current value from the file (defaults filled in): decimal **string**, int, bool, string, or string[] for `symbols` |
| `default` | any | schema default (null for `symbols`) |
| `in_file` | bool | the key is written explicitly in `config.yaml` (false = default) |

Errors: config unreadable → `503 unavailable` (as U1). An **invalid** file is not an error: the
answer has `file.valid: false` and the current values come from the raw YAML where they parse;
`settings-apply` then refuses (`config_invalid`) until the CLI fixes the file.

### 2.2 `GET /api/v1/profiles/{p}/secrets` (fixture `u4/settings/secrets.json`)

**Never returns values, lengths, prefixes or hashes of values.**

| key | type | notes |
|---|---|---|
| `daemon` | string | `up` \| `down` \| `no_ui_socket` |
| `restart_required` | bool or null | `.env` changed since the daemon loaded it (null = daemon not answering) |
| `items` | object[] | one per known secret (`taos.config.secrets.KNOWN_SECRETS`, fixed order) |

`item`: `{name, set (bool or null: null when the daemon is not answering — the dashboard cannot
read .env), changed_at (string or null: last web change from the audit; CLI edits are not
tracked), required (bool or null: needed by the config in the file, `required_secrets`, computed by
the daemon; null when it is not answering), features
(string[]: feature codes that use it, e.g. "llm_anthropic", "venue_binance", "telegram",
"research_github", "research_brave", "venue_hyperliquid", "solana_rpc", "heartbeat", "webhook"),
format (string: code of the accepted shape, §4.1)}`.

### 2.3 Daemon read method `ui.config` (rpc-ui.sock)

Added to the UI allowlist of B60 (`market`, `candles`, `ui.hello`, `ui.action`, `ui.refusal`,
**`ui.config`**). Read-only, no parameters. Answers `{config_hash (running), started_at,
env_restart_required (bool), secrets: {<NAME>: bool}, required: [<NAME>...]}` — booleans and
names only. Present only when the
daemon has web actions enabled (U3 rule).

## 3. Actions (all through U3 §3: Origin, `X-TAOS-Action`, JSON ≤ 8 KiB, whois identity in `dashboard.operators`, per-login rate limit, idempotency key, audit)

`POST /api/v1/profiles/{p}/actions/<name>`; new names:

| action | class | limit (dashboard; daemon 2x) | confirm |
|---|---|---|---|
| `settings-apply` | `settings` | 10 / 600 s | yes (profile name) |
| `settings-cancel` | `settings` | 10 / 600 s | no (cancelling only tightens) |
| `secret-set`, `secret-unset` | `secrets` | 5 / 3600 s | yes |
| `daemon-restart` | `restart` | 3 / 3600 s | yes |

Unknown body keys → `400 bad_request` (as U3).

### 3.1 `settings-apply` (fixtures `action_settings_apply.json`, `action_settings_staged.json`, `error_stale_base.json`, `error_config_invalid.json`)

Body: `confirm`, `base_hash` (64 hex: `file.file_hash` the UI showed), `changes`: 1..32 items
`{path, value}`. `value` type by field kind: `decimal` → **string** `"1.5"` (JSON numbers are
refused for decimals; money stays Decimal), `int` → integer, `bool` → boolean, `enum` → one of
`choices`, `time` → `"HH:MM"`, `symbols` → array (≤ 50) of `BASE/QUOTE` or `BASE/QUOTE:SETTLE`
(upper case, unique) = the **complete new list** for that venue. A path twice, a path outside §1,
`mode` or any CLI-only path → `400 bad_request` (`not editable`).

Daemon, under one lock per profile:

1. Reads `config.yaml`; `sha256(bytes) != base_hash` → refused **`stale_base`** (HTTP 409, nothing
   written; the UI reloads `settings` and shows the new values).
2. File must currently be valid (else `config_invalid`); venue of an allowlist path must exist
   (`unknown_venue`).
3. Classifies each change against the **file's** current value: `tightens` / `loosens` /
   `neutral` / `unchanged` (§1 directions; allowlist: removals = tighten part, additions = loosen
   part of the same change).
4. Builds the candidate = file + every change, and the immediate candidate = file + every change
   that is applied now; **both** must pass `TaosConfig` + `validate_combinations` + the `taos run`
   mode rule, else refused **`config_invalid`** with the issues in `message` (nothing written,
   nothing staged).
5. Applies now: tightening, neutral, and — when no delay applies — loosening. The delay applies
   (review M2) when the file's mode **or the daemon's running mode** is `live`/`live_micro`, or a
   U5 promotion stage to `live_micro`/`live` is open; then every loosening part (any
   `limit_kind` except `none`) is **staged** (§3.2) instead. A demotion to shadow therefore never
   shortens the delay while the live daemon still runs, and U5's `no_recent_loosening` gate blocks
   promotion for 24 h after a loosening made in shadow.
6. Writes (when something is applied now): backup of the current file (§3.3), then atomic write
   (§3.3), pending marker for the brick guard (§5), audit row in `settings_changes` with old/new
   file hash, old/new config hash and the diff.

`result_code`: `applied` | `staged` | `applied_and_staged` | `no_change`. `result`:

```json
{ "written": true, "old_file_hash": "…", "new_file_hash": "…",
  "old_config_hash": "…", "new_config_hash": "…",
  "backup": "config.yaml.20261112T050000Z", "comments_preserved": false,
  "restart_required": true,
  "changes": [ { "path": "risk.max_order_pct", "label": "Max order size", "old": "2",
                 "new": "1.5", "direction": "tightens", "applied": "now",
                 "staged_id": null, "due_at": null, "added": null, "removed": null } ],
  "staged": [ "st-…" ] }
```

`applied`: `now` | `staged` | `unchanged`. For `symbols`: `added`/`removed` arrays; a change with
both has two diff rows (`removed` applied now, `added` staged when the delay applies).

**Comments.** `config.yaml` is re-serialised from its parsed YAML (key order kept, numbers kept as
exact numbers, no defaults added), so **comments and blank lines are NOT preserved**. The file
gets a header comment naming the backup that still holds them, every response says
`comments_preserved: false`, and the UI must show it before the first apply ("comments will be
removed; the previous file is kept as backup …"). No ruamel dependency was added.

### 3.2 Loosening delay (B61) and `settings-cancel` (fixture `action_settings_cancel.json`)

When the delay applies (§3.1 step 5: file mode or running mode `live`/`live_micro`, or an open
promotion stage to one of them) a loosening part of a
change is not written; it is stored as a **staged** row (`settings_staged`, state.db) with
`due_at = now + 1800 s`. Rules that make it impossible to bypass:

- **Every** loosening is staged, however small (no threshold to slip under).
- The comparison is always against the **file** (what a restart would load), never against a
  staged value; a staged value is an absolute target.
- A new loosening of a path that already has a pending staged row **replaces** it and **restarts
  the clock** (`due_at = now + 1800 s`): repeated small changes can never shorten the wait, and
  several stages of one path never compound.
- Staged values are not in `config.yaml`: a restart, crash, `daemon-restart` or idempotent replay
  never activates them early.
- A tightening of a path drops that path's staged row (`superseded`); cancelling is always
  immediate and needs no confirmation.
- When due, the daemon first compares the file's **current** value of that path with the row's
  `old` (the file value when it was staged; for an allowlist, the list after the tightening part
  of the same action). Different (the operator changed that path outside the web, e.g. tightened
  it with the CLI) → the row becomes **`stale`**, audit `settings_staged_stale` (diff `{value,
  staged_old, file}`), **nothing is written** (review M1). Another spelling of the same value
  (`2` vs `2.0`, allowlist order) is not a change.
- When due and not stale, the daemon (check every 15 s; also right after start) re-reads the file, applies the
  target on top of the **current** file (allowlist: adds the staged symbols still missing),
  re-validates with the same schema; failure = row `failed` + audit, nothing written. Success =
  backup + atomic write + audit `settings_staged_applied`. It still needs a restart to take
  effect, like every change (§1).
- Delay is a code constant (1800 s), not a config field (a config field would itself be a bypass).

`settings-cancel` body: `staged_id` (`st-` + 16 hex). `result_code`: `cancelled` (`result`:
`{staged_id, path}`); refusal `not_staged` (already applied/cancelled/unknown).

### 3.3 Atomic write and backups

- Temp file in the profile directory, `O_CREAT|O_EXCL|O_NOFOLLOW`, mode/group copied from the
  previous file (provisioned profiles keep `0640` group `taos-ui`; others `0600`), write, `fsync`,
  `os.replace`, `fsync` of the directory. Never follows a symlinked `config.yaml` (refused).
- Backup before every write: `<profile>/.settings-backup/config.yaml.<UTC stamp>` (directory
  0700, files 0600; hidden so the dashboard share step skips it), **last 20 kept**. Same for `.env`
  (`.env.<stamp>`, 0600, **last 2**; review L4). `secret-unset` also **scrubs** that name's line
  from every `.env` backup, so no backup keeps a secret that was removed. The brick guard never
  restores `.env` (§5); these backups are only for manual recovery by the operator.

### 3.4 `secret-set` / `secret-unset` (fixtures `action_secret_set.json`, `action_secret_unset.json`, `error_bad_secret.json`)

Body: `confirm`, `name` (one of `KNOWN_SECRETS`, else `400 bad_request`), and for `secret-set`
`value` (string). Validation (dashboard and daemon, same code): 1..512 chars, no whitespace,
newline, control character, quote, backslash, `#`, `$` or backtick; **no `=`** except inside the
query string of the two URL secrets; plus the known shape of that name (§4.1). A failing value is
`400 bad_secret_format` whose message names only the rule, **never the value**.

Daemon: write-only. `.env` is rewritten line-wise (other lines and comments kept; the `NAME=` line
replaced, appended, or removed), backup first (§3.3), atomic write with mode `0600` owner `taos`,
the value registered with the log redaction filter at once, single-quoted in the file. The value is
**never echoed, logged, stored in `ui_actions` (params, result, detail, fingerprint) or in
`settings_changes`**: the idempotency fingerprint uses an HMAC with a per-process random key.
**Venue keys in live (review L3).** `secret-set` of a venue credential (`BINANCE_API_KEY`,
`BINANCE_API_SECRET`, `HYPERLIQUID_ACCOUNT_ADDRESS`, `HYPERLIQUID_API_WALLET_KEY`,
`SOLANA_RPC_URL`: every name whose feature is a venue) is refused with **`venue_key_live_cli_only`**
while the file mode or the running mode is `live`/`live_micro` (unreadable file = live): delaying it
like a risk loosening would mean storing the value in state.db, which never happens. The operator
sets it with the CLI/shell. `secret-unset` of a venue key stays available from the web (emergency
revocation).
`result`: `{name, set (bool), changed_at, restart_required: true}`; `result_code`: `secret_set`
| `secret_unset` | `not_set` (unset of a name that was not set; status `done`). Effect needs a
`daemon-restart` (keys are loaded once at start) — the response says so.

### 3.5 `daemon-restart` (fixtures `action_daemon_restart.json`, `error_not_supervised.json`)

Body: `confirm`. The daemon refuses unless:

- it runs under systemd (`INVOCATION_ID` set) → else `not_supervised` (nobody would start it
  again);
- `config.yaml` passes the full load (`config_invalid`), its mode is runnable by `taos run`, and
  `.env` loads with every secret the config requires (`secrets_invalid`);
- no restart is already pending (`restart_pending`).

Then it answers `status: done`, `result_code: restarting`, `result: {exit_code: 75,
restart_in_s: 1, config_hash, supervised: true}`, and ~1 s later stops cleanly (same shutdown
path as SIGTERM) and exits with **code 75**. `deploy/taos-run@.service` restarts it
(`Restart=on-failure` + `RestartForceExitStatus=75`, `RestartSec=15` → back in ~16 s). The UI then
polls `GET settings` until `running.daemon == "up"` and `restart_required == false`.

### 4.1 Secret shapes (`format` codes)

| name | format | rule |
|---|---|---|
| `ANTHROPIC_API_KEY` | `anthropic_key` | `sk-ant-` + 20..200 of `[A-Za-z0-9_-]` |
| `OPENAI_API_KEY` | `token` | 20..200 of `[A-Za-z0-9_.-]` |
| `BINANCE_API_KEY`, `BINANCE_API_SECRET` | `binance_key` | exactly 64 of `[A-Za-z0-9]` |
| `TELEGRAM_BOT_TOKEN` | `telegram_token` | `<5..12 digits>:<30..50 of [A-Za-z0-9_-]>` |
| `GITHUB_TOKEN` | `github_token` | `ghp_`/`gho_`/`ghs_`/`github_pat_` + 20..255 of `[A-Za-z0-9_]` |
| `BRAVE_API_KEY` | `token` | as above |
| `HYPERLIQUID_ACCOUNT_ADDRESS` | `evm_address` | `0x` + 40 hex |
| `HYPERLIQUID_API_WALLET_KEY` | `hex_key` | optional `0x` + 64 hex |
| `SOLANA_RPC_URL`, `HEARTBEAT_URL` | `https_url` | `https://host[:port]/path[?query]`, ≤ 512, `=`/`&` only in the query; host not `localhost`/`*.localhost`/`*.local`/`*.internal`/`*.lan`/`*.home.arpa`/`*.localdomain` and no IP literal outside global unicast (private, loopback, link-local, CGNAT/tailnet, reserved; legacy forms like `2130706433` or `127.1` included; IPv6 literals refused) — review L3 |
| `WEBHOOK_SECRET` | `shared_secret` | 32..256 of `[A-Za-z0-9_.~+/-]` |

## 5. Bad config never bricks the daemon (brick guard)

Today's incident: a config change made `taos run` fail on restart and systemd kept restarting a
daemon that could never start. Layers:

1. **Validate before writing** (§3.1 step 4) and **before restarting** (§3.5).
2. **Pending marker.** Every web write of `config.yaml` or `.env` **appends** one entry to
   `<profile>/.settings-backup/pending.json` (0600): file, the backup of the content just before
   that write, the new file hash (last 30 writes; a pre-review marker with one `files` entry per
   file is still read).
3. **Guard at every start.** `taos config-recover --profile <p>` runs as the **first**
   `ExecStartPre` (before `taos doctor`), and `taos run` runs the same guard itself before loading
   the config (non-systemd starts). With a marker present:
   - a file changed by the CLI since its last web write (hash differs) → its entries are dropped,
     nothing of it is restored (the operator owns that edit);
   - **rollback only when the current files are not startable** (review M3), judged by checks that
     are deterministic for the files: `config.yaml` parses (schema, combinations), its mode is
     runnable by `taos run`, and `doctor.mode_checks` passes (`.env` permissions, every required
     secret, Hyperliquid wallet keys, live adapter of the exchange). Python version, databases,
     log folder, dashboard TLS and every network check are **not** part of it, and neither is
     "the previous start never confirmed": a transient failure (network, OOM, crash after load)
     never restores anything, however many starts fail;
   - restore = the **most recent** web backup of `config.yaml` that is startable, after
     re-applying every tightening of the current file onto it (each editable field where the
     current value is tighter, allowlists cut to the intersection, `mode` never raised: paper <
     shadow < live_micro < live). A candidate that is still not startable is skipped; the failing
     file is kept as a backup;
   - **`.env` is never rolled back**: key rotations and removals always stand (a revoked key can
     never come back). When only `.env` makes the start fail, or no candidate starts, nothing is
     written and `config_rollback_skipped` is recorded with the reason.
   In both cases the marker is removed (the next start does not retry).
4. **Confirm.** `taos run` deletes the marker once the runtime, schedulers and sockets started
   (the new config is proven to start).
5. Rollbacks are recorded in `settings_changes` (`config_rolled_back`: `paths` = every effective
   value that changed, `diff` = `[{path, from, to}]` from the failing file to the restored one,
   `old_file_hash`/`new_file_hash`, `backup` = the backup used, `detail` = the failing check) and
   shown as `settings.recovery`; the restored file's own backup stays in `.settings-backup/`.

Effect: at most one failed start (~15 s) with a web change that makes the files unstartable, then a
startable file that is never looser than the failing one runs.

## 6. Audit (U2 extension)

New audit kind **`settings_change`** from state table `settings_changes` (fixture
`u4/settings/audit_settings_change.json`), in addition to the U3 `web_action` row every action
produces:

| summary_code | when |
|---|---|
| `settings_applied` | changes written now |
| `settings_staged` | loosening staged (delay) |
| `settings_staged_applied` | a staged change became due and was written |
| `settings_staged_cancelled` | cancelled (or superseded by a tightening) |
| `settings_staged_failed` | due but no longer valid; nothing written |
| `settings_staged_stale` | due, but the file value of that path changed since staging; nothing written (review M1, migration `0018`) |
| `secret_set`, `secret_unset` | `.env` changed (name only) |
| `daemon_restart` | restart requested from the web |
| `config_rolled_back` | the brick guard restored a backup |
| `config_rollback_skipped` | files not startable, but nothing may be restored (`.env` change, or no startable candidate) — review M3 (state migration `0018`) |

`actor` = `web:<login>` (`system` for due/rollback rows), `ref` = `{type: "settings_change",
id}`, `fields`: `{action_id, login, paths (string[]), secret (name or null), old_file_hash,
new_file_hash, old_config_hash, new_config_hash, backup, detail}` — never a secret value.
`meta.kinds` includes `settings_change`.

## 7. Stays CLI-only

| what | why |
|---|---|
| `mode` / promotion | U5 owns promotion (evaluation gates) |
| `venues.*` (type, exchange, testnet, endpoints, acks), `signer.*` | key/endpoint safety; acknowledgements must be typed in a shell |
| `dashboard.*` (auth, operators, operator_nodes, binds, TLS) | editing who is an operator from the web = privilege escalation |
| `webhook.*`, `scheduler.*`, `marketdata.*`, `research.*`, `memory.*`, `llm.provider/model/base_url/pricing/fallback/live_budget_usd` | not needed for day-to-day; complex combinations |
| raw YAML editing | the structured model is the only web surface |
| reading secret values | never, anywhere |
| agents / LLM tools / chat changing any of this | rule #2, unchanged |

## 8. Migration

- state `0015_settings`: `settings_changes` (audit), `settings_staged` (delay), indexes. Applied
  by `taos run` (the dashboard never migrates); before that `settings.staged` is `[]` with
  `staged_available: false` and the audit kind is absent.
