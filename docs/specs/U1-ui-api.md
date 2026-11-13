# U1 — Control-room read API (`/api/v1`) and SPA hosting

Status: contract for stage U1 of the control-room UI (decision B58). **Read-only**: no endpoint in
U1 changes trading state, risk limits, kill switch, config, or keys. The only non-GET routes are
`POST /api/v1/login` and `POST /api/v1/logout`, which only create/delete a dashboard session.

This file is the source of truth for the frontend. Realistic example responses, one per endpoint,
live in `tests/fixtures/ui_api/*.json`; the test suite checks that the real handlers return the
same shape (same keys, same JSON types) as those fixtures, so the frontend can mock from them. In fixtures a `null` may stand for a value that is a string
in real data (and vice versa) where the tables below say "or null". `stream.txt` is a raw example
of the event stream.

The API is served by the existing `taos dashboard` process (stdlib HTTP server, B46) next to the
old server-rendered page at `/` (unchanged). Access is over Tailscale only (or an SSH tunnel);
optionally the server speaks TLS (`dashboard.tls_cert` / `dashboard.tls_key`), see the runbook.

## 1. Conventions

### 1.1 Envelope

Every JSON response (success or error) is `application/json; charset=utf-8` and one of:

```json
{ "ok": true, "data": { "...": "..." }, "meta": { "api_version": "1", "server_time": "2026-11-11T05:00:00Z" } }
```

```json
{ "ok": false, "error": { "code": "not_found", "message": "not found" } }
```

`meta` always carries `api_version` and `server_time`. List endpoints add `limit` and
`next_cursor` (see 1.4). Some endpoints add documented extra keys to `meta`.

### 1.2 Error codes

| HTTP | `code` | When |
|---|---|---|
| 400 | `bad_request` | invalid query parameter / body (message says which) |
| 400 | `bad_cursor` | `cursor` is malformed, from another endpoint/filter, or has the wrong shape |
| 401 | `unauthorized` | no or invalid credentials, or the session expired. Never a redirect. |
| 403 | `forbidden` | cross-site request (`Sec-Fetch-Site: cross-site`, or a foreign `Origin` on POST), or (tailnet mode) a peer address that is not accepted |
| 409 | `login_not_used` | `POST /login` in tailnet mode |
| 404 | `not_found` | unknown route, **unknown profile, or a profile this session may not see** (indistinguishable on purpose) |
| 405 | `method_not_allowed` | method not allowed on this route (`Allow` header lists the allowed ones) |
| 413 | `payload_too_large` | login body larger than 4096 bytes |
| 415 | `unsupported_media_type` | login body not `application/json` |
| 421 | (plain text) | `Host` header not allowed (DNS-rebinding guard, before any JSON handling) |
| 429 | `rate_limited` | too many failed token attempts from this client; `Retry-After: 300` |
| 503 | `unavailable` | the data source is not readable right now (journal locked/missing/not migrated, daemon down for daemon-only data). The message says which; **nothing is ever fabricated** |
| 503 | `stream_busy` | the stream cap is reached; `Retry-After` given; fall back to polling |
| 503 | `busy` | too many ordinary connections from this address or in total; `Retry-After: 1`, retry |
| 500 | `internal` | unexpected bug; details only in the server log |

Error messages never contain tokens, secrets, or absolute filesystem paths.

### 1.3 Value formats

- **Timestamps**: ISO-8601 / RFC 3339 in UTC with a `Z` suffix, e.g. `2026-11-11T04:55:00Z`;
  fractional seconds may appear (`2026-11-11T04:55:00.123456Z`). Parse with `new Date(...)`.
  The UI decides the display zone (the operator trades on the WIB day; "today" in this API means
  the **WIB trading day**, the same day boundary as risk check R15).
- **Money, qty, price, percentages, leverage, USD costs**: JSON **strings** holding a plain
  decimal (`"1045.5"`, `"-0.25"`, `"0.0001234"`): no exponent, no thousands separator, `.` as
  decimal point, not rounded by the server (the UI formats). Never JSON numbers. `null` means
  "not known / not applicable"; it never means zero.
- **Counts, ages in seconds, ids of scheduler rows, token counts**: JSON integers.
- **Ages**: `*_age_s` are integers (seconds between the event and `meta.server_time`).

### 1.4 Pagination

Every list endpoint accepts:

- `limit`: integer 1..200, default 50 (400 `bad_request` outside that range or not an integer).
- `cursor`: opaque string from a previous response's `meta.next_cursor`. Treat it as a black
  box; it is only valid for the same endpoint, profile and filters. A malformed cursor is 400.

`meta.limit` echoes the effective limit; `meta.next_cursor` is `null` on the last page. Pages are
ordered newest first unless the endpoint says otherwise, and are stable while new rows arrive
(keyset pagination: new rows never shift older pages).

Series and aggregates (`equity`, `llm-costs`, `candles`, `risk`, `overview`) are not lists in this
sense: they are bounded by the server and documented individually.

### 1.5 Profiles

`{p}` in a path is a profile name. A session only ever sees the profiles whose token it presented
(B46). Unknown and forbidden profiles both answer `404 not_found` with the same body.

## 2. Authentication

The server runs in one of two modes, chosen by `dashboard.auth` in the config (B58). The SPA must
always start with `GET /api/v1/session` and branch on `data.auth`:

- `200` with `auth: "tailnet"` → no login screen at all; go straight to the dashboard.
- `200` with `auth: "token"` → already logged in (valid cookie).
- `401 unauthorized` → token mode without a session: show the token login screen.
- `403 forbidden` → this device is not allowed (tailnet mode, peer not accepted): show the message.

### 2.1 `tailnet` mode (`dashboard.auth: tailnet`)

No token, cookie or login (`?token=` is ignored; no cookie is ever set). A request is
authenticated **only by its TCP peer address** (the socket peer; `X-Forwarded-For`, `Forwarded`, `CF-Connecting-IP`, `X-Real-IP` and similar headers are
ignored). Accepted peers: Tailscale addresses (100.64.0.0/10, fd7a:115c:a1e0::/48). Loopback and
the dashboard's own listening address (= local processes on the Pi) are **refused** unless
`dashboard.trust_loopback: true` (only for local testing or a deliberate local proxy).
Non-Tailscale peers are closed silently in the accept path (no HTTP response at all). Tailscale
devices not listed in `dashboard.allowed_peers` (when set) get `403 forbidden` on every route
(JSON on the API, `403.html` for browser navigations). All profiles the dashboard was started with are visible.
Without `trust_loopback`, `Host: localhost` / loopback literals are refused too; `Host` must be
the bind IP or a name in `allowed_hosts`. The Host allowlist (421) and the cross-site rejection (`Sec-Fetch-Site: cross-site` → 403) apply
to every route in both modes; they are what stops a malicious web page in the operator's browser
(DNS rebinding / cross-site fetch) from driving the dashboard. State-changing routes in later
stages will additionally require a same-origin `Origin`.

### 2.2 `token` mode (default, `dashboard.auth: token`)

The existing model is unchanged: one token per profile in `<profile>/dashboard.token`; a session
cookie `taos_dash` (random id, HttpOnly, SameSite=Strict, Path=/, 12 h, in memory — gone after a
dashboard restart; with TLS also `Secure`). Credentials accepted on every API route, in order:

1. `Authorization: Bearer <token>` (scripts, curl),
2. `?token=<token>` (kept working; on `/api/v1/*` it authenticates the request but does **not**
   redirect),
3. the `taos_dash` session cookie (the SPA).

Unauthenticated API requests get `401` JSON `{"ok": false, "error": {"code": "unauthorized"}}`
with `WWW-Authenticate: Bearer realm="taos"`. A stale cookie is also cleared (`Set-Cookie ...
Max-Age=0`). Failed token attempts (bad bearer, bad `?token=`, bad login body token) count toward
the per-client lockout (10 failures / 5 min → 429 for everything from that client). A stale
session cookie does not count as a failure.

### `POST /api/v1/login`

**tailnet mode:** always `409` with `{"ok": false, "error": {"code": "login_not_used", "message":
"login is not used in tailnet mode"}}` (no cookie is set). The SPA never needs to call it.

**token mode:** request: `Content-Type: application/json`, body ≤ 4096 bytes:

```json
{ "token": "<contents of dashboard.token>" }
```

Same-origin required: `Origin` must be present and equal the request's own origin (scheme + `Host`
including port), and `Sec-Fetch-Site`, when sent, must be `same-origin` (`same-site` is refused).
Without `Origin` only scripts sending `Authorization: Bearer <token>` are accepted (token mode).
Otherwise `403 forbidden`.

On success: `200`, `Set-Cookie: taos_dash=...` and

```json
{ "ok": true, "data": { "profiles": ["binance-live"] }, "meta": { "api_version": "1", "server_time": "..." } }
```

If the browser already holds a valid session, the profiles are merged into a new session (same
as the `?token=` flow): log in once per profile token to watch several profiles.

Errors: 400 (not JSON / no string `token`), 401 (wrong token, counted), 403, 413, 415, 429.

### `POST /api/v1/logout`

Send `Content-Type: application/json` (body `{}`), else `415`. Same-origin rule as login. Deletes the server-side session (if any) and clears the
cookie. Always `200` with `data: {"logged_out": true}` (also when not logged in). In tailnet mode
it is a no-op that also answers `200` with `data: {"logged_out": true}`; hide the logout button
when `session.auth` is `"tailnet"`.

## 3. Endpoints

All `GET`; `HEAD` is accepted wherever `GET` is. Paths below are relative to `/api/v1`.

### 3.1 `GET /session`

Which profiles this session may see and server facts. Fixture: `session.json`.

| key | type | notes |
|---|---|---|
| `profiles` | string[] | visible profiles, in server order (tailnet mode: all served profiles) |
| `auth` | string | `"token"` or `"tailnet"` |
| `login_required` | bool | `true` in token mode, `false` in tailnet mode |
| `peer` | string | the client address as the server sees it (socket peer, e.g. `100.101.102.103`) |
| `server_version` | string | TAOS package version |
| `api_version` | string | `"1"` |
| `server_time` | timestamp | |
| `tls` | bool | the server speaks HTTPS |
| `tls_status` | object or null | null without TLS; else `{not_after, days_left (int), last_reload_error (string or null), last_reload_at}` — show a warning when `days_left` < 14 or `last_reload_error` is set |
| `stream` | object | `interval_s`, `heartbeat_s`, `max_duration_s` of `/stream` |
| `poll_interval_s` | int | suggested polling interval when not streaming |

### 3.2 `GET /profiles`

Fixture: `profiles.json`. Not paginated (bounded by the session's profiles; `next_cursor` always
`null`). Items: `name`, `mode` (`paper|shadow|live_micro|live`, `null` if the config is unreadable),
`base_currency`, `venues` (names), `available` (bool), `error` (string or `null`).

### 3.3 `GET /profiles/{p}/overview`

One profile's control-room summary. Fixture: `overview.json`. Cached server-side for 2 s.

| key | type | notes |
|---|---|---|
| `profile`, `mode`, `base_currency` | string | |
| `venues` | object[] | `name, type, market, exchange (null), testnet` |
| `equity` | object | `value, at, age_s, realized, unrealized, day_start, peak, pnl_today, drawdown_pct` — from the latest `pnl_snapshots` row; all `null` (and `at` null) when there is no snapshot yet |
| `realized_pnl_total` | decimal | sum of `positions.realized_pnl` |
| `unrealized_pnl_total` | decimal | sum of `positions.unrealized_pnl` as last written by the daemon |
| `daily_loss` | object | `used_pct` (loss today in % of day-start equity, ≥ 0; `null` without data), `limit_pct` (R15 `risk.daily_loss_pct`) |
| `drawdown` | object | `used_pct`, `limit_pct` (R16 `risk.max_drawdown_pct`) |
| `kill_switch` | object | `active` (bool), `global` (`null|"kill"|"panic"`), `venues` (`{venue: "kill"|"panic"}`) |
| `daemon` | object | `running` (bool, from the profile lock), `pid` (int or `null`; `-1` = locked but pid unreadable) |
| `reconciliation` | object[] | per venue: `venue, status (ok|dust_only|mismatch|error), at, age_s, diffs (int)` |
| `market_data` | object | from the running daemon over RPC: `available` (bool), `reason` (`null` or text when unavailable), `venue`, `transport` (`{agent, guardian}`: `websocket|rest|fallback|...`), `quotes` (`[{symbol, bid, ask, last, at, age_s}]`). When the daemon is down: `available:false`, `transport:null`, `quotes:[]` |
| `llm` | object | `spent_today_usd`, `budget_today_usd`, `unpriced_calls_today` (int) |
| `counts` | object | `open_positions`, `open_orders`, `strategies` (ints) |
| `alerts` | object[] | see below |

Alerts: `code` (stable; **translate by code**), `severity` = `info|warning|critical`, `message`
(a complete English sentence without raw numbers — fallback text only), and the structured fields
`venue`, `symbol`, `age_s` (int seconds), `count` (int), `value` and `limit` (decimal strings), `mode`
(e.g. `kill`/`panic`, reconciliation status). Every field is always present, `null` when not
applicable. The UI should treat unknown codes as generic alerts:

| code | severity | condition |
|---|---|---|
| `kill_switch_active` | critical | global or any venue kill/panic is on |
| `daemon_down` | warning | no process holds the profile lock |
| `unprotected_position` | critical | an open position without a stop price |
| `unbooked_tx_fee` | warning | `tx_fees` rows with `booked_at IS NULL` (B56: opening orders on that venue are refused by R5) |
| `reconciliation_mismatch` | critical | latest reconciliation of a venue is `mismatch` or `error` |
| `reconciliation_stale` | warning | latest reconciliation older than `risk.reconcile_kill_after_s` (`age_s`, `limit`) |
| `reconciliation_missing` | warning | positions exist but no reconciliation was recorded |
| `stale_pnl` | warning | latest PnL snapshot older than 10 minutes while the daemon runs |
| `stale_quote` | warning | a daemon quote older than `risk.max_price_age_s` |
| `llm_budget_exhausted` | warning | spent today ≥ budget today |
| `daily_loss_near_limit` | warning | daily loss ≥ 80 % of the limit |
| `strategy_load_errors` | warning | some strategy files fail to load |

### 3.4 `GET /profiles/{p}/equity?range=1d|7d|30d|all`

Default `range=7d`. Equity curve from `pnl_snapshots`. Fixture: `equity.json`.
`data`: `range`, `points` (`[{at, equity, realized, unrealized}]`, oldest first, at most 500),
`source_points` (int, rows in the range), `downsampled` (bool). Downsampling keeps, per time
bucket, the last snapshot of the bucket, plus the very first and last point of the range; values
are never interpolated or averaged.

### 3.5 `GET /profiles/{p}/positions`

Open positions (qty ≠ 0), ordered by `venue, symbol`. Paginated. Fixture: `positions.json`.
Items: `id, venue, symbol, side (long|short), qty (absolute), avg_entry, stop_price, stop_mode
(native|guardian|null), protected (bool: stop_price present), leverage, liquidation_price,
margin (isolated initial margin = |qty| × avg_entry / leverage; null for spot), realized_pnl,
unrealized_pnl, strategy (name or null), opened_at (from the open trade row, or null), updated_at,
mark_price, mark_age_s`. `mark_price` is the `last` price of the running daemon's quote for that
symbol, only when the quote comes from the same venue as the position and is not older than
`risk.max_price_age_s` (R4); otherwise both are `null` (never estimated). `mark_age_s` is an int.

### 3.6 `GET /profiles/{p}/orders?state=open|all`

Default `open` (PROPOSED, APPROVED, SUBMITTING, SUBMITTED, PARTIALLY_FILLED). Newest first.
Paginated. Fixture: `orders.json`. Items: `id, client_order_id, venue_order_id, venue, symbol,
role (entry|protective_stop|take_profit|close), side, type, status, qty, filled_qty, avg_price,
limit_price, trigger_price, reduce_only (bool), origin (agent|operator|guardian), strategy,
parent_order_id, created_at, updated_at`.

### 3.7 `GET /profiles/{p}/trades?state=closed|open|all&symbol=&strategy=`

Optional exact-match filters `symbol` (e.g. `BTC/USDT`) and `strategy` (strategy name).

Default `closed`. Trade cycles from the `trades` ledger (open → flat). Newest first (by
`closed_at` for closed, `opened_at` otherwise). Paginated. Fixture: `trades.json`.
Items: `id, venue, symbol, strategy, side (long|short), qty (filled qty of the entry order),
entry_price (avg price of the entry order), exit_price (qty-weighted average of the fills that
reduced the position between open and close; null for open trades or when unknown),
opened_at, closed_at, realized_pnl (null while open), fees` where `fees` is a list of
`{asset, amount}` summed over every fill of that venue/symbol between `opened_at` and
`closed_at` (fees are in their own asset; the server does not convert).

### 3.8 `GET /profiles/{p}/fills`

Newest first. Paginated. Optional `symbol=`. Fixture: `fills.json`. Items: `id, order_id, venue,
symbol, side, role, qty, price, fee, fee_asset, at, strategy`.

### 3.9 `GET /profiles/{p}/decisions?outcome=approved|rejected|all`

Risk Engine decisions on order intents, newest first. Default `all`. Paginated. Fixture:
`decisions.json`. Items:

| key | notes |
|---|---|
| `id, intent_id, decided_at, outcome (approved|rejected)` | |
| `failed_check` | e.g. `"R9"`, null when approved |
| `failure_category` | `policy|transient|null` |
| `intent` | `{venue, symbol, side, type, qty, limit_price, trigger_price, stop_loss, reduce_only, leverage, origin, rationale, created_at}` |
| `strategy` | name or null |
| `order_id` | the order created from the intent, or null |
| `checks` | every check in engine order: `{check, status (passed|failed|skipped|unknown), category, value, limit, detail}` — `skipped` = not applicable to this intent; `unknown` only for very old rows without the flag |
| `config_hash` | hash of the risk config that decided |

### 3.10 `GET /profiles/{p}/strategies`

Every strategy that loads from `<profile>/skills/` (same loader as the daemon, any status incl. draft), ordered by name.
Paginated. Fixture: `strategies.json`. `meta.load_errors` (int) = strategy files that failed to
load (names/details only in the CLI: `taos strategy validate`). Items: `name, version, status
(draft|active|watch|archived), decision_mode, timeframe, schedule, symbols, venues, sides,
leverage, last_signal ({at, symbol, direction, decision} or null)`.

### 3.11 `GET /profiles/{p}/signals?strategy=<name>`

Newest first. Paginated. Fixture: `signals.json`. Items: `id, at, strategy, venue, symbol,
direction (long|short|flat), strength, source (scan|monitor|webhook|operator), rationale,
decision (approved|rejected|null = no intent was formed), failed_check, reason`.

### 3.12 `GET /profiles/{p}/jobs`

Scheduler jobs (`state.db`), ordered by name. Paginated. Fixture: `jobs.json`. Items: `name,
schedule, next_run_at, updated_at, last_run ({status (running|ok|error|missed|skipped), slot,
attempts, detail, started_at, finished_at} or null)`. When `state.db` does not exist yet: `503
unavailable`.

### 3.13 `GET /profiles/{p}/pipeline`

Pipeline board (B49, `state.db`), newest runs first. Paginated over runs. Fixture:
`pipeline.json`. `data`: `available` (bool), `note` (string or null, e.g. not created / not
migrated), `runs` (`[{id, name, trigger, status, created_at, counts {status: int}, tasks: [{id,
key, kind, status, attempts, max_attempts, error}]}]`), `breakers` (open/half-open only: `{kind,
state, until}`), `proposal` (`{text, run_id, at, label}` or null — always labelled "usulan, bukan
order"; render as text, never HTML). `meta.next_cursor` pages the runs.

### 3.14 `GET /profiles/{p}/llm-costs?range=1d|7d|30d|all`

Default `7d`. Aggregates of `llm_costs` (summed with Decimal, never float). Fixture:
`llm_costs.json`. `data`: `range, total_usd, calls, budget_today_usd, spent_today_usd, by_day
([{day: "YYYY-MM-DD" (WIB), cost_usd, calls}], oldest first), by_model ([{model, cost_usd, calls,
input_tokens, output_tokens}]), by_task ([{task, cost_usd, calls}])`.

### 3.15 `GET /profiles/{p}/risk`

Every configured risk limit with current usage where the dashboard can compute it from the
journal (no secrets; no live prices). Fixture: `risk.json`. `data`: `limits` (`[{key, check,
value, unit, used, note, note_code}]`), `allowlist` (`{venue: [symbols]}`), `config_hash` (of the latest
decision, or null). `used` is `null` when not computable from the journal alone (e.g. exposure
needs live prices) and `note` says why. `note_code` is the stable code for `note` (currently only
`needs_live_prices`, or `null`); translate by `key` and `note_code`. Units: `pct`, `quote`, `usd`, `x`, `s`, `count`, `bool`.

### 3.16 `GET /profiles/{p}/candles?symbol=&timeframe=&limit=`

Closed candles for the price chart plus trade markers. `symbol` and `timeframe` required;
`limit` 1..1000, default 200. Optional `venue` (defaults to the daemon's venue). Fixture:
`candles.json`.

Source: the dashboard process has no internet. Candles come from the **running daemon's candle
cache** (`market.duckdb`, closed candles the daemon already fetched for strategies/ATR) through
the read-only RPC method `candles`. Nothing is fetched from an exchange for the UI. If the daemon
is down: `503 unavailable` ("daemon is not running"). If the daemon has no cached candles for
that symbol/timeframe: `200` with `candles: []`. Cached in the dashboard for 10 s.

`data`: `venue, symbol, timeframe, source ("daemon_cache"), candles ([{open_time, open, high,
low, close, volume}], oldest first), markers`. Markers come from the journal: fills of that
symbol inside the candle window (`{kind: "entry"|"exit", at, price, qty, side, order_id}`; entry
= fill of an `entry` order, exit = fill of `close`/`protective_stop`/`take_profit`), plus the
current stop of the open position (`{kind: "stop", at: null, price, qty, side, order_id}`).

Timeframes accepted: `1m 5m 15m 1h 4h 1d` (the daemon's timeframes).

`symbol` must be in the profile's allowlist or a loaded strategy's symbols, and `venue` (if given)
must be a configured venue name, allowlist venue or venue exchange; otherwise `400 bad_request`
before the daemon is asked. After a daemon failure the dashboard waits 15 s before asking that
profile's daemon again (`503 unavailable` in between).

### 3.16b `GET /profiles/{p}/kill-switch`

Kill switch history from `kill_switch_events`, newest first. Paginated. Fixture:
`kill_switch.json`. Items: `id, scope (global|venue), venue (null for global), mode (kill|panic),
action (on|off), trigger (operator|R15|R16|breaker|stop_failure|...), actor, at`. The current
state is in `overview.kill_switch`.

### 3.17 `GET /stream` (Server-Sent Events)

`text/event-stream`. Same authentication as other routes (cookie for `EventSource`). Events:

| event | data | when |
|---|---|---|
| `hello` | `{"profiles": [...], "interval_s": 5, "heartbeat_s": 15, "max_duration_s": 900}` | first event |
| `overview` | `{"profile": "x", "overview": <same object as /overview data>}` or `{"profile": "x", "error": {code, message}}` | every `interval_s`, one per visible profile |
| `heartbeat` | `{"server_time": "..."}` | every `heartbeat_s` |
| `bye` | `{"reason": "max_duration" | "shutdown" | "unauthorized"}` | right before the server closes the stream |

Every event has an `id:` (increasing integer) and the stream starts with `retry: 5000`. The
server ends each stream after `max_duration_s` (the browser's `EventSource` reconnects by itself)
and on shutdown. If the session expires the stream sends `bye` with `unauthorized` and closes: go
to the login screen.

Limits: at most 8 concurrent streams per server and 4 per client address, separate from the
normal connection cap. A stream whose client disconnects frees its slot within about 0.25 s. Over the cap: `503 stream_busy` JSON with `Retry-After: 30` — the UI then
polls `/overview` every `poll_interval_s`. A client that stops reading is disconnected after the
write timeout (10 s). Streams do not hold a slot of the normal connection pool, and normal
requests keep their 30 s total deadline.

## 4. SPA hosting

| path | response |
|---|---|
| `/app`, `/app/`, `/app/<anything not under assets>` | `index.html` of the built SPA (client-side routing), `Cache-Control: no-cache` |
| `/app/assets/<file>` | the hashed asset, `Cache-Control: public, max-age=31536000, immutable`, MIME by extension (`.js .css .woff2 .woff .svg .png .ico .webp .json .map .txt .html`); unknown extension = 404 |
| no build present | `/app` answers 200 with a short plain "UI not built" page |
| `/` | with a build present: `302` to `/app/` (after the Host / cross-site / peer checks, no auth
  needed); without a build: the old server-rendered page as before |
| `/legacy` | the old server-rendered page (same auth as before) |
| `webapp/403.html` | optional. In tailnet mode a refused peer navigating to `/`, `/legacy` or
  `/app*` with `Accept: text/html` gets this file as the 403 body. Requirements: no `<script>`,
  exactly one plain `<style>` block (no attributes). The server hashes that block at startup and
  sends `Content-Security-Policy: default-src 'none'; style-src 'sha256-<hash>'; img-src 'none';
  base-uri 'none'; form-action 'none'; frame-ancestors 'none'`. Otherwise (missing file, no or
  several style blocks, a script): plain-text 403. API paths always get the JSON 403 |

The SPA lives in the package directory `src/taos/dashboard/webapp/` (`index.html`, `assets/*`)
and is shipped in the wheel. Build the SPA with base path `/app/` (Vite: `base: "/app/"`), asset
names hashed, fonts self-hosted, no CDN. `/app/*` is reachable **without** authentication (the
bundle contains no data); all data is behind `/api/v1`.

Headers on `/app` responses:

```
Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:;
  font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self';
  frame-ancestors 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
X-Frame-Options: DENY
```

Compared with a bare `default-src 'self'`, this CSP additionally allows `data:` images and is
otherwise the same or stricter (explicit `object-src 'none'`, `base-uri 'none'`,
`frame-ancestors 'none'`). No inline scripts and **no inline styles** (`style-src 'self'` only): put every style in the
bundled CSS. (Libraries that inject `<style>` tags at runtime are not allowed; style attributes
set from JS via CSSOM, `el.style.x = ...`, are allowed by CSP.) Paths containing `..`, encoded
slashes, backslashes or NUL are refused (404).

## 5. Read-only RPC methods used by the dashboard

The dashboard asks the profile's running daemon over its unix socket `<profile>/rpc.sock` (owner
only, 600) using only these read-only methods (enforced by an allowlist in
`taos.dashboard.daemon` and an architecture test):

- `market` → `{"venue", "transport": {"agent", "guardian"}, "quotes": [{"symbol", "bid", "ask",
  "last", "source_ts", "received_ts"}]}` (latest quotes held by the daemon's feeds; no I/O).
- `candles` (params `symbol`, `timeframe`, `limit` ≤ 1000, optional `venue`, optional `end`) →
  `{"venue", "symbol", "timeframe", "candles": [{"open_time", "open", "high", "low", "close",
  "volume"}]}` read from the daemon's candle cache only (no exchange request). `end` (Q1, B64:
  ISO time with timezone, capped at now) returns the `limit` closed candles before it, so the
  live-significance endpoint can page back through the cache.

At most one RPC call per profile is in flight from the dashboard at a time and results are cached,
so the dashboard never occupies more than one of the daemon's RPC slots (`taos kill` stays
reachable).

## 6. Contract changes after the first version (commit ade0142)

- be0222e: `session.auth`, `session.login_required`, `session.peer`; tailnet mode; `POST /login`
  answers 409 `login_not_used` in tailnet mode; timeframes are `1m 5m 15m 1h 4h 1d`; strategies
  lists every loadable strategy.
- real-server test: alerts gain `age_s`, `count`, `value`, `limit`, `mode` and complete messages
  without raw numbers; new alert code `reconciliation_missing`; risk rows gain `note_code`; stream
  caps 8/4; ordinary connections over the cap (48 total, 24 per address) get `503` with
  `Retry-After: 1` and body `{"ok":false,"error":{"code":"busy",...}}` instead of an empty reply.
- security review: `session.tls_status`; error code `bad_cursor`; strict `Origin` on POST and JSON
  content type on logout; tailnet mode refuses loopback/own-address peers (silent close) unless
  `trust_loopback`; candles validates `symbol`/`venue`; free text fields are redacted
  (`***`) and absolute paths shortened; `Cross-Origin-Resource-Policy` and
  `Cross-Origin-Opener-Policy: same-origin` on every response.
- later: positions `mark_price` + `mark_age_s`; trades `symbol`/`strategy` filters; new
  `GET /profiles/{p}/kill-switch`; `/` redirects to `/app/` when a build exists, old page at
  `/legacy`; optional `webapp/403.html` for refused peers; `.html`/`.webp` assets.
- U3 (B60): `session` gains `identity`, `can_act`, `act_reason` (see `docs/specs/U3-ui-api.md`
  §2.2). §5: since U3 the dashboard reaches the daemon only through `<profile>/rpc-ui.sock` (its
  own allowlist and connection slots, group `taos-ui`); it never connects to `rpc.sock`.
