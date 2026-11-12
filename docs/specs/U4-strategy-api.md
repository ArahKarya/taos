# U4b — Strategy editor from the web (`strategies/*`, `actions/strategy-*`)

Status: contract for stage U4b of the control-room UI (decision B62). The operator edits
strategies (`skills/<name>/SKILL.md`), creates them from the shipped templates, activates drafts,
archives and restores them from the web. Everything in `docs/specs/U1-ui-api.md`, `U2-ui-api.md`
and `U3-ui-api.md` still applies (envelope, error codes, profile isolation, the U3 action framework
of §3: Tailscale identity + `dashboard.operators`, `Origin` + `X-TAOS-Action: 1` + JSON,
idempotency, rate limits, audit). This file only adds. Realistic example responses live in
`tests/fixtures/ui_api/u4/strategy/*.json`; the test suite checks the real handlers return the same
shape (same keys and JSON types; `null` matches any type; `result`, `params`, `fields` have
dynamic keys).

**Privilege separation is unchanged.** The dashboard (`taos-dash`) reads `skills/` (0640) and
`state.db` (`mode=ro`) but can never write a strategy file. Every write is executed by the DAEMON
(`taos run`) through `rpc-ui.sock` `ui.action`, which re-validates identity, body, confirmation,
rate limit and idempotency exactly as in U3. No new RPC method: `ui.action` gains action names.
Agents and LLM tools still cannot activate anything: the agent's `skill` toolset only writes
`status: draft`, `created_by: agent` files (B30) and the web chat toolset has no `skill` toolset
at all (U3 review M2).

## 1. The edit rule (B62)

What a save does depends on the **current status of the file on disk** (`status:` of the parsed
file; an unparsable file is judged by its raw `status:` line, and a missing/unknown status counts
as `active` = fail closed):

| current status | `strategy-save` | why |
|---|---|---|
| `draft` | writes `SKILL.md` (atomic) | drafts never run |
| `active`, `watch` | **staged**: stored as a new version in `state.db`, the file is NOT touched | the runner (and the next restart) keeps running exactly what was activated; the staged content only reaches the file through `strategy-activate` (review + typed confirmation + pin) |
| `archived` | refused `archived` | restore to `draft` first; an archived file therefore always holds the content that last ran, so restoring to `watch` never runs unreviewed text |

Further rules for every save:

- The saved content must parse with the SAME loader/schema as the daemon (`skills.loader`), keep
  `name` equal to the folder, keep the **same `status`** as the file (`status_changed`: status
  changes only through activate / pause / archive / restore) and the **same `created_by`**
  (`created_by_changed`: an agent-made strategy stays agent-made, so FR-SKL-03 pinning applies).
- `base_sha256` (the sha256 the editor loaded) must equal the current file's sha256 for a
  file-save and for a staged save (`base_changed`, HTTP 409). The daemon re-checks right before
  `os.replace` (compare-and-swap); a change in between is also `base_changed`.
- Size ≤ 20 000 bytes UTF-8 (the agent draft limit, `MAX_SKILL_BYTES`), no NUL/control characters
  other than tab/newline (`too_large`, `bad_request`). Content that the log redactor would mask
  (looks like a key/token) is refused (`contains_secret`).
- Symlinks are refused at every level (`skills/`, the folder, `SKILL.md`), the file must be a
  regular file ≤ 256 KiB (`symlink_refused`, `not_regular_file`).
- The write: temp file in the same folder (`O_CREAT|O_EXCL|O_NOFOLLOW`, mode of the folder: 0640
  in a provisioned 2750 folder, else 0600), `fsync`, compare-and-swap, `os.replace`, `keep_mode`,
  directory `fsync`. Owner stays the daemon user.
- **Agent-made pinning.** `taos run` only runs a `created_by: agent` strategy whose file sha256 is
  the one the operator reviewed (`skill_reviews`). A file-save changes the sha256, so the review no
  longer matches and the strategy does not run until it is activated again. A staged save does
  not touch the file, so the reviewed version keeps running. Pause/archive/restore only change the
  `status:` line (trusted code) and keep an existing review, as the curator and U3 pause do.
- **Un-pause** (U3 `strategy-unpause`) is additionally refused (`not_paused`) when any U4 write
  (`strategy-save`, `-activate`, `-archive`, `-restore`) of that strategy happened after the web
  pause: un-pausing must never turn edited content active.

**Activation never takes effect silently and never hot-swaps code**: like `taos skill activate`,
the new content runs after the next `taos run` restart (`result.restart_required: true`). The
running daemon keeps the strategy objects it loaded (its in-memory status changes only for
archive, which stops it at the next tick). Restoring to `watch` makes the strategy eligible for the
B28 curator `watch → active` rule again (pinned strategies are excluded), exactly like a strategy
the curator itself moved to `watch`.

## 2. Reads (dashboard, `mode=ro`, no writes)

All under `/api/v1/profiles/{p}/`. Strategy names `[a-z0-9][a-z0-9-]{0,63}`; anything else is
`404 not_found`. Reads follow the U1 read rules (no `can_act` needed). Before migration `0016` the
version endpoints answer `503 unavailable`.

### 2.1 `GET strategies/{name}/source` (fixture `source.json`)

Works for files that do not parse (so a broken file can be fixed). Not paginated.

| key | type | notes |
|---|---|---|
| `name` | string | folder name |
| `status`, `created_by`, `version` | string or null | from the parsed file; `status` falls back to the raw `status:` line; null when unknown |
| `sha256` | string | of the exact bytes on disk |
| `bytes` | int | file size |
| `content` | string or null | exact text (no clipping: the editor needs the exact bytes); null when `too_large` |
| `too_large` | bool | file > 20 000 bytes: not editable from the web |
| `redacted` | bool | the text contained something the redactor masks; `content` is the masked text and the file is not editable from the web |
| `parse_error` | string or null | loader error (YAML positions only, as U2 `strategy-errors`) |
| `edit_mode` | string | `file`, `staged` or `refused` (§1) |
| `edit_reason` | string or null | `archived`, `too_large`, `redacted`, `symlink_refused`, `not_regular_file` when refused |
| `review` | object or null | `{reviewed_at, sha256_prefix, matches_file}` from `skill_reviews` |
| `review_required` | bool | `created_by: agent` (runs only when `review.matches_file`) |
| `staged` | object or null | newest staged version not yet superseded: `{version_id, sha256, created_at, login}` |

### 2.2 `GET strategies/{name}/versions` (fixture `versions.json`)

Newest first. Bounded history (review L5): per strategy the daemon keeps the newest 30 `staged`
rows and, separately, the newest 30 `created`/`saved`/`restored` rows; `activated`, `baseline` and
`archived` rows are never pruned (what actually ran, the pre-web content, and archives).
Items: `{id (int), sha256, kind, status, bytes, login, action_id, base_sha256, created_at, live
(bool: equals the file now), reviewed (bool: equals the reviewed hash)}`. `kind`:

| kind | written by |
|---|---|
| `baseline` | the file content found before the first U4 write that replaced it (edits from the CLI/shell/agent are captured this way) |
| `created` | `strategy-create` |
| `saved` | `strategy-save` to the file (draft) |
| `staged` | `strategy-save` of an `active`/`watch` strategy (not in the file) |
| `activated` | `strategy-activate` (the exact text written, `status: active`) |
| `archived`, `restored` | `strategy-archive`, `strategy-restore` |

### 2.3 `GET strategies/{name}/versions/{id}` (fixture `version.json`)

One item plus `content` (exact text; `redacted` as in 2.1).

### 2.4 `GET strategies/{name}/diff?from=<ref>&to=<ref>` (fixture `diff.json`)

`ref` = a version id or `live` (default `from=live`, `to` required). Unified line diff (3 lines of
context) of the two texts. Result: `{from: {ref, sha256, bytes}, to: {...}, identical (bool),
added (int), removed (int), diff (string, ≤ 64 KiB), truncated (bool)}`. Redacted when either
side would be.

### 2.5 `GET strategy-templates` (fixture `templates.json`)

The shipped examples (`taos.skills.examples`): `{name, description, sha256, bytes}`.

### 2.6 `POST strategies/validate` (fixtures `validate_ok.json`, `validate_errors.json`)

Validate without saving. Same CSRF rules as actions (§3 U3 steps 1–5: `Origin` same-origin,
`X-TAOS-Action: 1`, `application/json`, `Content-Length`, body ≤ 64 KiB), no `can_act` needed
(it writes nothing and is not audited), rate limited per peer (60 / 60 s, `429 rate_limited`).
Like actions it is off in token mode (`403 token_mode`).
Body: `{content (string), name (string, optional: the folder it would be saved to)}`. It parses
with the same loader/schema and runs the activation dry-run (`skills.activation.dry_run`: schedule,
allowlist symbols, venue, event channels, **risk overrides may only tighten**) against the
profile's `config.yaml`. The daemon repeats the same checks with its own config on save/activate.

| key | type | notes |
|---|---|---|
| `valid` | bool | no errors (notes do not count) |
| `sha256`, `bytes` | string, int | of `content` as UTF-8 |
| `errors` | object[] | `{code, message, line (int or null, 1-based in the file), path (string or null, e.g. "signals.0.fast")}` |
| `notes` | string[] | `activation.explain` notes (non-blocking) |
| `parsed` | object or null | `{name, status, created_by, version}` when the frontmatter parsed |
| `save` | object or null | with `name`: what `strategy-save` would do now: `{mode: file|staged|refused|new, reason (code or null)}` |

Error `code`s: `too_large`, `encoding`, `frontmatter` (fence missing), `yaml`, `schema`, `name`
(not the folder), `schedule`, `risk_overrides` (loosening or unknown limit), `symbols`, `venues`,
`event_source`.

## 3. Actions (daemon)

`POST /api/v1/profiles/{p}/actions/<name>`, everything of U3 §3 applies. Rate class `control`
(20 / 60 s) for all. Body limit 64 KiB for `strategy-save` (it carries the file), 8 KiB for the
rest. Confirm = profile name, as in U3.

| action | body (besides `idempotency_key`) | confirm | `result_code` | `result` |
|---|---|---|---|---|
| `strategy-save` | `strategy`, `content`, `base_sha256` | no | `saved` / `staged` | `{strategy, mode (file|staged), sha256, version_id, status, live_sha256, review_invalidated (bool)}` |
| `strategy-create` | `strategy` (new name), `template` | no | `created` | `{strategy, template, sha256, version_id, status: "draft"}` |
| `strategy-activate` | `strategy`, `sha256`, optional `version_id`, `confirm` | yes | `activated` | `{strategy, sha256, version_id, status_before, status_after: "active", restart_required: true, notes (string[])}` |
| `strategy-archive` | `strategy`, `confirm` | yes | `archived` | `{strategy, status_before, status_after: "archived", sha256, version_id}` |
| `strategy-restore` | `strategy`, `to` (`watch` or `draft`), `confirm` | yes | `restored` | `{strategy, status_before: "archived", status_after, sha256, version_id}` |

Fixtures: `action_strategy_save.json`, `action_strategy_save_staged.json`,
`action_strategy_create.json`, `action_strategy_activate.json`, `action_strategy_archive.json`,
`action_strategy_restore.json`, `error_base_changed.json`, `error_overrides_loosen.json`.

**Activate = `taos skill activate` semantics.** The UI shows the exact text (`source` for the
file, `versions/{id}` for a staged version) with its sha256; the operator types the profile name;
the action sends that `sha256` (+ `version_id` for a staged/older version). The daemon: loads the
text (live file when no `version_id`; else the version row, whose content must hash to `sha256`),
refuses `sha_mismatch` when the hash differs from what was reviewed, refuses `archived` (restore
first; never archived → active), `already_active` when the live file is active and the same text,
runs the parse + dry-run with its own config (`validation_failed`, or `overrides_loosen` when a
risk override would loosen a profile limit), sets `status: active` (only the status line), writes
atomically with compare-and-swap against the live file read at the start (`base_changed`), and
records the sha256 of the written file in `skill_reviews` (the FR-SKL-03 pin, also for operator
strategies, as the CLI does). Notes include "agent-made strategies run on paper only" outside
paper mode.

**Create** copies a shipped template into `skills/<name>/SKILL.md` with `name: <name>`, `status:
draft`, `created_by: operator`, `pinned: false` (folder 2750/0700 as the profile). Refusals:
`exists` (folder exists, with or without SKILL.md), `unknown_template`.

**Archive** (`active`/`watch`/`draft` → `archived`) changes only the status line, keeps an
existing review, tells the running scheduler (archived strategies stop at the next tick; open
positions keep their stops; exits of an archived strategy are the operator's, like the curator).
**Restore** only from `archived` (`not_archived`), to `watch` or `draft`, never `active`
(`bad_request`).

Other refusal codes: `unknown_strategy` (no folder/SKILL.md), `unknown_version`,
`invalid_strategy` (parse error; message has the first error, the UI uses §2.6 for all),
`status_changed`, `created_by_changed`, `archived`, `base_changed`, `too_large`,
`contains_secret`, `symlink_refused`, `not_regular_file`, `already_archived`.

### 3.1 Backtest this version

`POST actions/backtest` (U3) accepts an optional `version_id` (int). The daemon writes that
version's exact content to a private temporary skills folder (0700, removed after the job) and
starts the same child CLI with `--skills-dir <tmp>` (a hidden `taos backtest` option that only
changes where the strategy is loaded from). Live files and data are not touched; the job row's
`params` records `version_id` and `sha256`. Refusal `unknown_version`.

## 4. Audit (U2 extension)

Every U4 action writes its `ui_actions` row (kind `web_action`, as U3). Content changes also
appear as kind `strategy_version` from `strategy_versions` (fixture
`audit_strategy_version.json`), baseline rows excluded:

| summary_code | kind |
|---|---|
| `strategy_created` | `created` |
| `strategy_saved` | `saved` |
| `strategy_staged` | `staged` |
| `strategy_version_activated` | `activated` (the `skill_reviews` row also appears as `strategy_activated`) |
| `strategy_archived`, `strategy_restored` | `archived`, `restored` |

`actor` = `web:<login>`, `fields`: `{strategy, version_id, kind, status, sha256_prefix,
base_sha256_prefix, action_id}`, `ref` = `{type: "strategy_version", id}`. `meta.kinds` includes
`strategy_version`.

## 5. Migration

- state `0016_strategy_versions`: table `strategy_versions` (`id` autoincrement, `name`,
  `sha256`, `kind`, `status`, `bytes`, `content`, `login`, `action_id`, `base_sha256`,
  `created_at`), indexes `(name, id)` and `(created_at)`. Applied by `taos run`.

## 6. Deliberately not in U4b

- Editing `scripts/`/`references/` of a skill (B32: scripts are never executed; the web only edits
  `SKILL.md`).
- Deleting a strategy (archive instead; history stays).
- Hot-reloading new strategy content into the running daemon (restart, as the CLI).
- Promotion, config/limit/allowlist changes (rule #2; other U4 stage).
