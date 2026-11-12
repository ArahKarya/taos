# TAOS web control room (U1 + U2)

Read-only monitoring UI for TAOS, served by `taos dashboard` at `/app/`. It reads the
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
- **Pengaturan** stays a placeholder (U3).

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
