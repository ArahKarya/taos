# U5 — Mode promotion from the web (`promotion`, `actions/promote*`, `actions/demote`)

Status: contract for stage U5 of the control-room UI (decision B63). U5 adds **mode promotion
and demotion** (paper → shadow → live_micro → live) to the web, plus a **promotion history**
(before U5 promotions were not journaled; U2 had to say "not recorded"). Everything in
`docs/specs/U1-ui-api.md`, `U2-ui-api.md` and `U3-ui-api.md` still applies (envelope, error
codes, value formats, pagination, profile isolation, Tailscale identity + `dashboard.operators`,
privilege separation, `Origin` + `X-TAOS-Action: 1` + JSON ≤ 8 KiB, typed confirmation,
idempotency, rate limits, audit). This file only adds. Realistic example responses live in
`tests/fixtures/ui_api/u5/*.json`; the test suite checks that the real handlers return the same
shape (same keys and JSON types; `null` matches any type; `result`, `fields` have dynamic keys).

## 0. Principles

1. **Same rules as the CLI.** The checklist is built from `taos.promote.assess`, the exact
   function `taos profile promote` uses (criteria, guidance, comparison with paper, per-strategy
   evaluation from `promote_eval`). A requirement that fails in the CLI fails on the web. The web
   adds **gates of its own on top** (kill switch, reconciliation now, pending tx fees, privilege
   separation, restart pending, doctor checks for the target mode): the web is never more lenient
   than the CLI, only stricter.
2. **No override from the web.** Every checklist item must be `pass`; `unknown` counts as not
   passing. There is no body key, header or action that skips an item (unknown keys are `400
   bad_request`). Anything beyond the rules (editing `config.yaml` by hand, a new profile for
   paper → shadow) stays a shell/CLI matter (B63).
3. **The daemon decides and writes.** The evaluation runs in the daemon (it can read `.env` to
   check secrets are present; the dashboard cannot) and is reached through `rpc-ui.sock`
   (`ui.promotion`, read-only). Promote/demote go through `ui.action` like every U3 action; the
   daemon re-validates identity, body, confirmation and rate limit, re-evaluates the checklist,
   and writes `config.yaml` atomically with a backup.
4. **Live promotion is delayed.** Promotion to `live_micro`/`live` is **staged** first and can
   only be committed after a cool-off (§3.2), re-evaluating every item at commit time.
5. **Demotion reduces risk**: typed confirmation, no delay, never blocked by the gates (a kill
   switch or an unhealthy reconciliation is a reason to demote, not a reason to refuse it).

## 1. Mode ladder (unchanged rules of `taos profile promote`)

| current | next (promotion) | where it applies | lower (demotion) |
|---|---|---|---|
| `paper` | `shadow` (or `live_micro` when every live venue is Hyperliquid testnet, B39) | **a new profile** (journals start clean): guidance only, `applies_here: false` | — |
| `shadow` | `live_micro` | this profile (`mode:` line of `config.yaml`) | — (paper runs as its own profile) |
| `live_micro` | none: full live needs the live-capital decision T3 | — | `shadow` |
| `live` | none (highest) | — | `live_micro` |

`demote` to `paper` on the same profile is not offered: a paper run needs paper venues and a
clean journal (same reason the CLI never turns paper into shadow in place).

## 2. `GET /api/v1/profiles/{p}/promotion`

Query: `paper` (paper profile to compare with, the CLI's `--paper`), `script` (the CLI's
`--script-profile`), `baselines` (`true`|`false`, default `false`: buy & hold needs a market
data fetch by the daemon, same as `taos profile promote --baselines`). Profile names are
`[a-z0-9][a-z0-9_-]{0,63}` (else `400 bad_request`). The dashboard caches the daemon's answer for
10 s per (profile, query). Review L2: the daemon keeps its own cache **per key** (paper, script,
baselines; at most 16 keys, oldest dropped first) and evaluates each key fully at most once per
10 s, so alternating queries cannot force back-to-back evaluations; the dashboard limits `GET
promotion` to 30 per 60 s **per peer** (`429 rate_limited` with `Retry-After`). Fixture `u5/promotion.json`.

| key | type | notes |
|---|---|---|
| `evaluated` | bool | false when the daemon cannot be asked (then the checklist is empty) |
| `reason` | string or null | `daemon_down`, `daemon_no_ui_socket`, `daemon_actions_off`, `daemon_too_old` (UI socket without `ui.promotion`), `evaluation_failed` (the CLI evaluator raised, e.g. the `paper` profile has no journal; `guidance` carries the message) |
| `profile` | string | |
| `current_mode` | string or null | `mode` in `config.yaml` now |
| `running_mode` | string or null | mode the running daemon was started with |
| `restart_required` | bool | `current_mode != running_mode` (a promotion/demotion was written; restart `taos run`) |
| `next` | object or null | `{mode, applies_here (bool), ready (bool: every item passes), delayed (bool), delay_s (int), commit_window_s (int), confirm (string[]: "profile", "mode"), blocked_by (string[] item ids)}`; null when there is no higher mode |
| `demote` | string[] | modes this profile may be demoted to now (§1) |
| `checklist` | object[] | §2.1 |
| `comparison` | object or null | shadow vs paper: `{paper_profile, matched, agree, agreement_pct (decimal string or null), disagreements, only_profile, only_paper}` (ints) |
| `evaluation` | object or null | FR-EVAL-04 per strategy, information only (§2.2) |
| `warnings` | string[] | evaluation warnings ("does not beat its script version ...", Q1 "indistinguishable from random entries ..."), doctor `warn` items, "live checks (`taos doctor --live`) are not run from the web" |
| `guidance` | string or null | the CLI guidance text |
| `stage` | object or null | the active staged promotion: `{id, from_mode, to_mode, staged_by, created_at, not_before, expires_at, state ("cooling_off"\|"ready"\|"expired"), remaining_s (int)}` |
| `evaluated_at` | string or null | ISO time of the evaluation |

### 2.1 Checklist items

`{id, label, source ("cli"|"web"), status ("pass"|"fail"|"unknown"), value (string or null),
threshold (string or null), detail (string)}`. `unknown` = could not be determined (read error,
no data); it blocks like `fail`.

| id | source | pass when | value / threshold |
|---|---|---|---|
| `days_running` | cli (paper) | `days >= 14` since the first PnL snapshot | days / `>= 14` |
| `closed_trades` | cli (paper) | `>= 30` closed trades | count / `>= 30` |
| `days_in_shadow` | cli (shadow) | `>= 7` days since the first external baseline | days / `>= 7` |
| `clean_reconciliation` | cli (shadow) | no `mismatch`/`error` reconciliation in the last 7 days | count / `0` |
| `compared_with_paper` | cli (shadow) | fails when no `paper` profile is given (the CLI's "pass --paper") | — |
| `behaves_like_paper` | cli (shadow) | at least one shared signal (review the differences) | agree/matched / `matched > 0` |
| `shadow_history` | cli (shadow, B39) | Hyperliquid testnet: not required | — |
| `kill_switch_off` | web | no kill switch (global or any venue) | active scopes |
| `reconciliation_healthy` | web | every live venue's latest reconciliation is `ok` and ≤ 180 s old | `<venue>: <status> <age>s` / `ok, <= 180s` |
| `no_pending_tx_fees` | web | no unbooked transaction fee (B56) on any venue | count / `0` |
| `privilege_separation` | web | the dashboard user is privilege-separated (static check of `taos doctor`, U3 §1) | — |
| `no_restart_pending` | web | `config.yaml` mode equals the running mode | config / running |
| `no_recent_loosening` | web (target `live_micro`/`live`; review M2) | label "no risk loosening applied or staged in the last 24 h": no editable setting (U4a §1, any `limit_kind`) was loosened in the last 24 h — applied at once (`settings_applied` row `direction: loosens`), staged (`settings_staged` row created), or a staged loosening applied (`settings_staged_applied`) — and none is still pending, whatever its age. Detail names the latest path and when promotion becomes possible | number of loosened paths / `0 in 24 h` |
| `target_config_valid` | web | `config.yaml` with `mode: <target>` passes schema + combination validation | — |
| `doctor:<name>` | web | each offline `taos doctor` check for the target mode (`env_permissions`, `secrets` (presence only, never values), `llm_pricing`, Hyperliquid wallet, public-data venues) is not `fail` (`warn` passes and is listed in `warnings`) | — |

The web gates and doctor items are only added when the next mode applies to **this** profile
(shadow → live_micro); for paper the next step is a new profile and only the CLI items are shown.
`reconciliation_healthy` treats `ok` and `dust_only` as healthy (like the heartbeat). A web gate
whose reader fails is `unknown` (`could not be read: <error type>`). `config_readable` (unknown)
replaces the gates when `config.yaml` cannot be read. Item ids are stable; labels/details are
English text for display (translate by id).

### 2.2 `evaluation`

`{since, until, baselines (bool), notes (string[]), strategies: [{name, decision_mode (string or
null), net_return_pct, max_drawdown_pct, sharpe, expectancy, win_rate_pct, trades (int),
llm_cost, buy_and_hold_pct, script (object or null: the same metric keys of the side-by-side
script run), script_note, warning (string or null), significance (object or null),
significance_warning (string or null)}]}`. Numbers are decimal strings or null.
Warnings never change `ready` (FR-EVAL-04), exactly like the CLI.

Q1 (B64): `significance` is the live edge-vs-random block of `docs/specs/Q1-significance.md` §3.3
(`{all, recent, trials, computed_at}`, each window a §1.4 object or null), computed over the Q1
default window (180 days / last 30 trades), not the metric period above.
`significance_warning` is "<name>: results so far are indistinguishable from random entries
(p_adj=…); consider more paper time before promoting." when `all` is `random_like` with
`episodes >= 20`, else null; it is also listed in the top-level `warnings`. `warning` keeps only
the script-baseline warning, so existing readers see the same text as before.

## 3. Actions

All through `POST /api/v1/profiles/{p}/actions/<name>` with the U3 §3 rules. New names:

| action | class (rate limit) | body (besides `idempotency_key`) |
|---|---|---|
| `promote` | `promotion` (6 / 3600 s; daemon 12) | `confirm` (profile name), `target` (mode), `confirm_mode` (= `target`), optional `paper_profile`, `script_profile` |
| `promote-commit` | `promotion` | `confirm`, `confirm_mode` (= the staged target), `stage_id` (`ps-[0-9a-f]{16}`) |
| `promote-cancel` | `control` (20 / 60 s) | `stage_id` |
| `demote` | `emergency` (6 / 60 s) | `confirm`, `target` |

Validation errors use the U3 codes: `confirm` not the profile name or `confirm_mode` not equal to
`target` → `400 confirm_mismatch`; unknown keys (e.g. `override`, `force`) → `400 bad_request`.

### 3.1 `promote`

1. `target` must be the evaluated `next.mode` (`target_mismatch`); no next mode → `no_promotion`;
   `applies_here: false` (paper) → `new_profile_required` (the guidance names the CLI steps).
2. Gates, in this order, each its own `result_code`: `kill_switch_active`,
   `reconciliation_unhealthy`, `tx_fees_pending`, `privsep_missing`, `restart_pending`,
   `recent_loosening` (item `no_recent_loosening`, review M2); then any
   other failing/unknown item → `not_ready` (message lists the item ids).
3. Another active stage for this profile → `already_staged`.
4. Target `live_micro`/`live` (every target that applies today): the promotion is **staged**:
   `status: "accepted"`, `result_code: "staged"`, `result: {stage_id, from_mode, to_mode,
   not_before, expires_at, delay_s}`. Nothing changes in `config.yaml` yet. (A future target
   without a delay would apply at once like 3.2 step 4.)

### 3.2 `promote-commit` — the cool-off

The stage can be committed only when `not_before <= now < expires_at` by the **daemon's clock**
(`delay_s` = 900 s cool-off, then a 3600 s commit window). A commit refused for any reason
leaves the stage open (fix the cause and commit again inside the window). Earlier: `cool_off` (message gives
the seconds left); later: `stage_expired`; unknown/already finished stage: `stage_not_found` /
`stage_not_pending`; `confirm_mode` not the staged target: `confirm_mismatch`.

At commit the daemon **re-evaluates the whole checklist** with the stage's `paper_profile` /
`script_profile` and applies every rule of 3.1 again (a kill switch set during the cool-off
refuses the commit). Then it writes `config.yaml` (§4), records `applied`, and answers `status:
"done"`, `result_code: "applied"`, `result: {stage_id, from_mode, to_mode, backup,
restart_required: true}`. The running daemon keeps its mode until restarted (`taos run` reads
`config.yaml` at start): `restart_required` is true in `GET promotion` until then, and further
promotions refuse with `restart_pending`. To restart from the web the UI then calls the U4a
action `daemon-restart` (`docs/specs/U4-settings-api.md`: typed profile confirmation, only under
systemd, refused when the file would not pass the start check); once the daemon is back,
`running_mode` equals the file's mode and `restart_pending` clears. If the new mode cannot start
(e.g. venue keys missing), the start guard restores the previous file (§4) and Audit shows
`config_rolled_back`; `promotion_events` keeps the `applied` row, and the checklist again shows
the restored mode.

### 3.3 `promote-cancel`

Cancels an active stage (`cancelled`); finished/unknown → `stage_not_pending` /
`stage_not_found`. No confirmation (cancelling reduces risk).

### 3.4 `demote`

`target` must be in `demote` of §2 (`not_demotable` otherwise). Refused while the running mode
holds open positions (`positions_open`): in shadow TAOS would no longer manage the real position,
so close it first (`panic`) — the native stops stay at the venue. Not blocked by kill switch,
reconciliation, fees or privilege separation. Writes `config.yaml` (§4), cancels an active stage
(`result.cancelled_stage`), records `demoted`; `status: "done"`, `result_code: "demoted"`,
`result: {from_mode, to_mode, backup, restart_required: true, cancelled_stage, pending_settings,
warning}`.

Review M2 — a demotion is never a shortcut around the U4a 30-min loosening delay:

- demote does **not** cancel, apply or advance staged setting loosenings: `pending_settings` lists
  their ids (`[]` when none; `null` when `settings_staged` could not be read), `warning` says they
  stay pending with their due time (null when none);
- `settings-apply` stages a loosening when the **file** mode **or the running** mode is
  `live`/`live_micro`, or a promotion stage to `live_micro`/`live` is open (U4a §3.2). So right
  after a demotion, while the live daemon still runs, loosenings are still staged;
- after a restart in shadow, loosenings apply at once (shadow sends no order), but they block the
  next promotion for 24 h through `no_recent_loosening`, and every loosening during the cool-off is
  staged and blocks the commit (the checklist is re-evaluated at commit).

## 4. Writing `config.yaml`

Shared by the CLI (`taos profile promote --yes`) and the daemon (`taos.promotion.config_write`),
and since the U4a/U5 integration a thin layer over the U4a settings writer
(`taos.settings.configwrite.write_config`, the same one `settings-apply` uses): only the value of
the first `mode:` line changes (comments and everything else are kept, exactly the CLI's
rewrite); the new text is validated **before** anything is written; the previous file is copied
to `<profile>/.settings-backup/config.yaml.<YYYYmmddTHHMMSSffffffZ>` (0600, hidden folder 0700
shared with U4a, last 20 kept, never overwritten); the new file is written to a temp file in the
same folder (`O_EXCL|O_NOFOLLOW`), fsynced and `os.replace`d (atomic), keeping the original
file's permission bits and group (0640 `taos-ui` in a provisioned profile, 0600 otherwise); a
symlinked `config.yaml` is refused. In the daemon the write holds the U4a settings lock (one
writer of `config.yaml` per profile) and leaves the U4a start-guard marker
`.settings-backup/pending.json`: `taos config-recover` (first `ExecStartPre` of `taos-run@`) and
`taos run` restore the last file that started when the promoted config fails to load, fails
`taos doctor`, or a start with it never completed. The CLI writes no marker (an operator's own
change is never rolled back).

## 5. History and audit

State migration `0017_promotions` adds `promotion_events` (append-only, written only by the
daemon and the CLI; nothing is backfilled: promotions before U5 stay unrecorded).

`GET /api/v1/profiles/{p}/promotion/history?cursor=&limit=` (fixture
`u5/promotion_history.json`), newest first, keyset paginated: `{id, at, event ("staged" |
"cancelled" | "applied" | "demoted" | "refused" | "failed"), from_mode, to_mode, stage_id,
actor, source ("web" | "cli"), login, action_id, code, detail, failed (string[] item ids),
not_before, expires_at, backup}`. Before migration: `503 unavailable`.

Refusals of `promote`/`promote-commit`/`demote` by the checklist or gates are recorded both as
`refused` events here and in `ui_actions` (U3 kind `web_action`). Validation/identity refusals
(before the evaluation) are only in `ui_actions`. CLI applications (`--yes`) are recorded with
`source: "cli"`, `actor: "operator:cli"`.

Audit (U2 feed) gains kind `promotion` (fixture `u5/audit_promotion.json`): `summary_code`
`promotion_<event>`, `actor` = the event's actor, `ref: {type: "promotion_event", id}`,
`fields: {event, from_mode, to_mode, code, source, stage_id, detail}`.

## 6. `rpc-ui.sock`

The UI handler registry gains one read method, `ui.promotion` (params `paper_profile`,
`script_profile`, `baselines`), served only when the daemon has web actions on. It changes
nothing. The allowlist is now `market`, `candles`, `ui.hello`, `ui.action`, `ui.refusal`,
`ui.promotion`.

## 7. Stays CLI/shell-only (B63)

| what | why |
|---|---|
| paper → shadow / paper → live_micro (B39) | needs a new profile (`taos init`, keys in `.env`, copy SKILL.md) |
| any override of a failing item | the web has none (B63); the operator edits `config.yaml` in a shell, consciously |
| `taos doctor --live` (venue/LLM network checks) | network checks with keys; run them before restarting |
| live_micro → live | blocked for everyone until T3 (live capital) is decided |
