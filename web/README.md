# TAOS web control room (U1 + U2 + U3)

Monitoring UI with confirmed operator actions (U3) for TAOS, served by `taos dashboard` at `/app/`. It reads the
`/api/v1` contract in `docs/specs/U1-ui-api.md` and `docs/specs/U2-ui-api.md`. The built files are committed in
`src/taos/dashboard/webapp/` because the Pi has no Node.

## Commands

```bash
cd web
pnpm install
pnpm dev:mock        # http://localhost:5173/app/ with the built-in mock API
pnpm dev             # proxies /api to a real dashboard (TAOS_API, default http://127.0.0.1:8787)
pnpm build           # type-check + bundle into ../src/taos/dashboard/webapp (commit the result)
pnpm check           # typecheck + lint + unit tests + licence gate + build
pnpm e2e             # Playwright smoke (desktop 1280 + phone 375) against the production bundle
pnpm screenshots     # regenerate web/screenshots/ (dark/light, desktop/phone)
pnpm exec playwright install chromium   # once, for e2e
```

### Against a real dashboard (no mocks)

`tests/real/` drives the built SPA against a running `taos dashboard`; it also writes
`screenshots/real/` (375, 768, 1440, 1920 px). The dashboard loads the build into memory at
start, so **restart it after every `pnpm build`**.

```bash
# throwaway profile; keep TAOS_HOME short (AF_UNIX socket paths max ~104 bytes on macOS)
export TAOS_HOME=/tmp/tu && uv run taos init demo
# config: dashboard.auth: tailnet, dashboard.port: 18787; optional `uv run taos run --profile demo`
uv run taos dashboard --profile demo
cd web && TAOS_REAL_URL=http://127.0.0.1:18787 pnpm exec playwright test -c playwright.real.config.ts
# daemon stopped: TAOS_REAL_DAEMON=down; token mode: TAOS_REAL_AUTH=token TAOS_REAL_TOKEN=$(cat …/dashboard.token)
# U2 data without a running daemon: fill the profile with tests/integration/dashboard/u2_seed.py
# (seed_u2(paths)) and add TAOS_REAL_SEEDED=1 (its decisions are synthetic rows, not 19-check
# Risk Engine output)
```

Auth (contract §2): the app always starts with `GET /api/v1/session`. In `tailnet` mode there is
no login at all (the status line and Sistem show `auth tailnet <peer>`, logout is hidden); in
`token` mode a 401 shows the token login. A 403 shows the "device not allowed" screen (retry
with `r`). `public/403.html` is a self-contained page the server can return for 403 on `/app`
itself (its only inline `<style>` has CSP hash `sha256-T9kMHWttRhVaicNccV5UgzGZzWl5nmcuRMfjOc9JEwc=`).

Mock (all values invented): tailnet mode by default, three profiles (paper, live_micro, live).
Cookie `taos_auth=token` switches to token mode with tokens `demo-token-not-a-secret` (all
profiles) and `demo-token-paper-only`. Cookie `taos_mock` picks a scenario: `normal`, `empty`,
`error` (503 on journal reads), `busy` (stream refused, polling fallback), `forbidden` (403).

## Layout of the code

| path | what |
|---|---|
| `src/api/` | contract types, fetch client (envelope, 401 → login), endpoints, TanStack Query hooks |
| `src/live/` | SSE connection: pure reducer (`streamState.ts`) + provider, polling fallback |
| `src/lib/decimal.ts` | all number formatting from decimal strings (big.js for arithmetic, never float) |
| `src/i18n/id.ts` | every UI string (Indonesian); add `en.ts` with the same keys later |
| `src/ui/` | TUI primitives: Pane, Table (stacks on phones), Meter, Tag, Signed, Spark, states |
| `src/app/` | shell: status line, rail, key bar / tab bar, palette, help, keyboard, login |
| `src/views/` | Beranda, Trading, Risiko, Sistem; U2: `logs/`, `audit/`, `strategies/`, `research/`, `agents/` (each a lazy chunk) |
| `src/api/*U2.ts`, `src/i18n/u2.ts` | U2 types, endpoints, queries and text; imported only by the lazy U2 screens |
| `mock/` | contract fixtures (copied from `tests/fixtures/ui_api`) + an invented-data mock API |

## Design notes

Terminal idiom on purpose: one monospace font (JetBrains Mono NL, bundled, OFL-1.1; full glyph
set for box drawing and block elements, no ligatures), sharp corners, panes with their title in
the top border, aligned columns with header rules, `[ OK ]`/`[FAIL]`/`[WARN]` tags, block meters,
a status line on top and a key-hint bar at the bottom.

- **Amber phosphor** is the default primary: base text is a dim warm tone, so green profit and
  red loss figures stand out from it. A green phosphor would make profit blend into body text.
  Green and a light "paper" scheme are switchable (palette or `t`); `system` follows the OS.
- Profit/loss always carry a sign and ▲/▼ besides colour. Live mode turns the whole status line
  inverse red; `live_micro` is an inverse yellow badge; kill switch is an inverse red tag and a
  banner.
- Motion: blinking block cursor on the live indicator and prompts, one-shot flash on changed live
  numbers (background only, no layout shift), 140 ms view fade. Scanlines are optional and off by
  default. All of it is disabled under `prefers-reduced-motion`.

Contrast (WCAG AA, normal text) against the background, computed with the antislop checker:

| scheme | fg | muted | primary | profit | loss | warn text | info |
|---|---|---|---|---|---|---|---|
| amber `#0c0b09` | 10.2 | 5.5 | 10.7 | 10.7 | 7.0 | 14.6 | 10.0 |
| green `#070a08` | 12.2 | 6.2 | 11.7 | ≥11 | ≥7 | ≥14 | ≥9 |
| paper `#f3efe4` | 12.5 | 6.2 | 5.3 | 5.2 | 5.7 | 6.0 | 5.6 |

White on the live/kill red `#b3201a`: 6.7.

## U2 screens

- **Log** (`0`, `g l`): history from `GET /logs`, then the `log` events of a second
  `EventSource` on `/stream?logs=<p>`; if that stream is refused (cap 4 per address) it polls
  the newest page every 5 s. `tail -f` behaviour: pinned to the bottom until the operator scrolls
  up, then a sticky "N baris baru" button (`G`). Pause (`f`) keeps receiving into a held queue.
  Level toggles `d i w e`, source (logger prefix) and text filter are client-side over the buffer.
  DOM budget: 5000 lines in memory, at most 1000 matching lines rendered, each line
  `content-visibility: auto` (no virtualiser: wrapped lines on a phone have variable height).
  Level is always printed as a word; colour only reinforces it.
- **Audit** (`9`): one feed, translated by `summary_code` (unknown codes get a generic line),
  day rules in WIB, rows open in place, refs link to the screen that shows the record.
- **Strategi** (`5`): list + `/strategi/<p>/<name>` detail. The playbook goes through
  `src/lib/markdown.ts` (own small parser to plain data, rendered as React text: raw HTML shows
  as text, links are text with the target in `⟨…⟩`, never `<a>`). Overrides are compared with
  the profile limits from `/risk` (`[KETAT]` = stricter). Backtests: not persisted, says so.
- **Riset & Pipeline** (`7`): run list + task DAG as an indented tree (`src/lib/dag.ts`), the
  synthesis proposal boxed as `[USULAN, BUKAN ORDER]`, event classifications with a confidence
  meter and a live expiry countdown, channel status (never "ready", only "no recorded problem").
- **Agent** (`6`): session metadata with the delegation tree, memory, pending proposals.
- **Pengaturan** stays a placeholder (U4).

## U3 write actions

The first actions that change state. Contract: `docs/specs/U3-ui-api.md`. Code: `src/actions/`
(dialog, runner, specs, outcome bar), `src/api/*U3.ts`, `src/api/chat.ts`, `src/i18n/u3.ts`,
`src/lib/{confirm,idempotency,backtest,sse}.ts`.

Safety is a UX feature:

- **Never one click.** Every action opens one terminal-style confirmation (`ActionDialog`, a
  modal `<dialog>`: focus trap, Esc/[×]/Batal cancel). It states profile, mode (live = an inverse
  red band "UANG SUNGGUHAN", live_micro = inverse yellow), scope/venue, open positions and orders,
  and in one sentence what will happen. One policy table (`lib/confirm.ts`) decides what the
  operator must type: kill, panic, resume, un-pause and fee waiver need the profile name typed;
  resume, un-pause and fee waiver also need a reason (≥ 3 chars, goes into the audit). The
  confirm button says why it is disabled.
- **Risk-reducing is fast to reach**: kill from the status bar KILL segment (every screen, also
  on a phone) and `Shift+K`; the name field has focus at once, Enter sends. Kill/panic per
  scope sit in Risiko. **Risk-increasing** (resume, un-pause) is never on the status bar; resume
  shows the server's rule (e.g. a loss-limit kill cannot be resumed until the next WIB day) and
  stays disabled while the rule refuses.
- **Acting identity** ("bertindak sebagai <login> · <device>") next to every action; when the
  session has `can_act: false` every action stays visible but disabled with the translated reason.
- **Idempotency**: one key per opened dialog (`useActionRunner`). Double clicks are dropped
  synchronously; an unknown outcome (no answer, 5xx, timeout) keeps the key and offers "Kirim
  ulang (kunci sama)", so the server answers from the first request instead of acting twice; a
  definitive refusal rotates the key. Actions are never retried automatically.
- **After every action**: `[ OK ]`/`[FAIL]` + text translated by `code` (unknown codes fall back
  to a line with the code), a link to the audit row (`/audit/<p>?id=…` opens it expanded), the
  outcome repeated under the status line until dismissed (also after Esc), and the affected
  queries refreshed (overview/kill banner, kill history, strategy, backtests, memory, pipeline).
- **Operator chat** (Agent): says up front that web chat has the same powers as Telegram, streams
  the reply (POST + SSE framing, `api/chat.ts`), shows budget/busy/daemon state, history from all
  channels, Enter sends, Shift+Enter newline.
- **Backtest** (Strategi detail): form limited to the server limits (range, timeframes, jobs at
  once), job progress, cancel ("Hentikan job"), persisted results.

Mock: cookie `taos_act=off` = session cannot act; `taos_act_fault=timeout` = the first send of
each key answers 504 after acting (tests the same-key resend). `POST /api/v1/__mock/reset`
(mock only) resets the action state between e2e tests.

## U4/U5: settings, keys, restart, strategy editor, promotion

Contracts: `docs/specs/U4-settings-api.md`, `U4-strategy-api.md`, `U5-ui-api.md`. Code:
`src/views/settings/`, `src/views/strategies/editor/`, `src/views/promotion/`, `src/lib/{settings,
restart,remaining,editor,promotion}.ts`, `src/i18n/{u4settings,u4strategy,u5,codesU45}.ts`; mock
`mock/{u45,u4settings,u4settingsModel,u4strategy,u4strategyText,u5}.ts`.

- **Pengaturan** (`8`, `/pengaturan/<p>`): fields by kind with unit, range, default, direction;
  edits stay in view memory and build the JSON patch; review = grouped diff (memperketat /
  melonggarkan / netral), the 30-minute delay for loosening in live/live_micro, restart and
  comments-lost warnings, typed profile name. `stale_base` keeps the edits and asks for a reload.
  Staged rows count down from `remaining_s` (anchored to the answer time, never client clock vs
  ISO). The last automatic rollback is a red box at the top.
- **Kunci API**: names, set/required/features/format only. The value is a password field inside
  the dialog, cleared as soon as it is sent and gone when the dialog closes (no storage, no
  query cache). After an unknown outcome it must be typed again for the same-key resend.
- **Restart daemon**: typed; then `GET settings` every 2 s until `running.started_at` changes;
  shows the running config hash and whether `recovery` changed (= rollback).
- **Editor strategi** (`/strategi/<p>/<name>/edit|versi`, `/strategi/<p>/_baru`): see
  `src/views/strategies/editor/`; save sends `base_sha256`, active/watch become a staged version;
  activation shows the exact text + sha256 + dry-run and needs the typed name.
- **Promosi mode** (`/sistem/<p>/promosi`): checklist `[ OK ]/[FAIL]/[ ?? ]`, stage → cool-off →
  commit window, profile AND mode typed; `restart_required` links to the restart action.

Mock: profile `hl-shadow` (shadow) for the promotion flow; cookies `taos_mock_cooloff=<s>`
(shorter cool-off), `taos_mock_unsupervised=1` (restart refused `not_supervised`). On a Mac the
real dashboard answers `act_reason: local_peer` (every request is loopback): run the real suites
with `TAOS_REAL_U3_REASON=local_peer`.

## Q1: edge vs acak

Contract: `docs/specs/Q1-significance.md` §4. Code: `src/views/q1/Significance.tsx`,
`src/lib/significance.ts` (parsing the untyped result block, status → tag, §3.4 rule),
`src/api/*Q1.ts`, `src/i18n/q1.ts`; mock `mock/q1.ts`.

- **Backtest jobs**: a finished job has an "Edge vs acak" disclosure; the newest finished one is
  open. It reads `result.significance` / `result.trial` from `GET backtests/<id>` (the list only
  carries the summary). Older jobs and sweep say "no test", never crash.
- **Strategi detail**: card for `GET strategies/<name>/significance` (all + last 30 trades) and,
  when `recent` is random-like with ≥ 20 episodes, an advisory `[PERTIMBANGKAN JEDA]` banner that
  only points at the existing pause action (no button in it, nothing pauses by itself).
- **Promosi**: the evaluator's warning is translated (other warnings stay as sent); an optional
  per-strategy `significance` adds a chip column.
- Chip: `[KUAT]` green, `[INDIKATIF]` amber, `[MIRIP ACAK]` red, `[DATA KURANG]` muted; with
  insufficient data p is shown as "data kurang". Mock: `demo/momentum` shows the banner,
  `demo/mean-revert` insufficient data.

## CSP and hosting

The page runs under `default-src 'self'; style-src 'self'` with no inline scripts or styles.
Vite's asset inlining is off (no `data:` fonts). lightweight-charts' attribution logo is turned
off because it injects a `<style>` tag; the Apache-2.0 NOTICE attribution and the link to
tradingview.com are shown under the chart instead. The chart chunk is lazy-loaded.

Client-side routes (`/app/trading/<profile>` …) need the server's SPA fallback (contract §4).

## Licences

Runtime (shipped): react, react-dom, react-router, @tanstack/react-query, big.js, jetbrains-mono
(package MIT, font OFL-1.1): MIT; lightweight-charts: Apache-2.0. `pnpm license-check` enforces the
allowlist; the only non-permissive dev tool is lightningcss (MPL-2.0, Tailwind's CSS compiler,
build-time only, not shipped), which is allowed explicitly by name.
