/**
 * U4 reads and actions: settings + API keys (U4a) and the strategy editor (U4b). Actions go
 * through `postAction` (U3 framework: action header, JSON, one idempotency key per intent).
 */
import { get, getPage, request, type Result } from "./client";
import { ACTION_HEADER, postAction, type ActionArgs } from "./endpointsU3";
import type { Change, Secrets, Settings, StrategyDiff, StrategySource, StrategyTemplate, StrategyVersion, StrategyVersionDetail, Validation } from "./typesU4";

const p = (profile: string) => `/profiles/${encodeURIComponent(profile)}`;
const s = (profile: string, name: string) => `${p(profile)}/strategies/${encodeURIComponent(name)}`;

export const apiU4 = {
  settings: (profile: string) => get<Settings>(`${p(profile)}/settings`),
  secrets: (profile: string) => get<Secrets>(`${p(profile)}/secrets`),
  settingsApply: (profile: string, baseHash: string, changes: readonly Change[], x: ActionArgs) => postAction(profile, "settings-apply", x, { base_hash: baseHash, changes }),
  settingsCancel: (profile: string, stagedId: string, x: ActionArgs) => postAction(profile, "settings-cancel", x, { staged_id: stagedId }),
  secretSet: (profile: string, name: string, x: ActionArgs) => postAction(profile, "secret-set", x, { name }),
  secretUnset: (profile: string, name: string, x: ActionArgs) => postAction(profile, "secret-unset", x, { name }),
  daemonRestart: (profile: string, x: ActionArgs) => postAction(profile, "daemon-restart", x),

  source: (profile: string, name: string) => get<StrategySource>(`${s(profile, name)}/source`),
  versions: (profile: string, name: string) => getPage<StrategyVersion>(`${s(profile, name)}/versions`, { limit: 30 }),
  version: (profile: string, name: string, id: number) => get<StrategyVersionDetail>(`${s(profile, name)}/versions/${id}`),
  diff: (profile: string, name: string, from: string, to: string) => get<StrategyDiff>(`${s(profile, name)}/diff`, { from, to }),
  templates: (profile: string) => get<StrategyTemplate[]>(`${p(profile)}/strategy-templates`),
  /** Not an action (writes nothing) but CSRF-protected like one: same header and JSON body. */
  validate: (profile: string, content: string, name?: string, signal?: AbortSignal): Promise<Result<Validation>> =>
    request<Validation>(
      `${p(profile)}/strategies/validate`,
      { method: "POST", headers: { "Content-Type": "application/json", [ACTION_HEADER]: "1" }, body: JSON.stringify(name ? { content, name } : { content }), signal },
      { retryBusy: false },
    ),
  strategySave: (profile: string, name: string, content: string, baseSha256: string, x: ActionArgs) => postAction(profile, "strategy-save", x, { strategy: name, content, base_sha256: baseSha256 }),
  strategyCreate: (profile: string, name: string, template: string, x: ActionArgs) => postAction(profile, "strategy-create", x, { strategy: name, template }),
  strategyActivate: (profile: string, name: string, sha256: string, versionId: number | null, x: ActionArgs) =>
    postAction(profile, "strategy-activate", x, versionId === null ? { strategy: name, sha256 } : { strategy: name, sha256, version_id: versionId }),
  strategyArchive: (profile: string, name: string, x: ActionArgs) => postAction(profile, "strategy-archive", x, { strategy: name }),
  strategyRestore: (profile: string, name: string, to: "watch" | "draft", x: ActionArgs) => postAction(profile, "strategy-restore", x, { strategy: name, to }),
};
