/**
 * U3 write actions and the reads that support them (docs/specs/U3-ui-api.md). Every POST carries
 * `X-TAOS-Action: 1`, JSON, same-origin credentials (the browser adds `Origin`), and the
 * caller's idempotency key (one key per operator intent). Only the keys the server schema knows
 * are sent: unknown keys are refused.
 */
import { get, getPage, request, type Result } from "./client";
import type { PageArgs } from "./endpoints";
import type { ActionName, ActionResult, ActionsInfo, BacktestDetail, BacktestJob, ChatTurn, MemoryProposal } from "./typesU3";

export const ACTION_HEADER = "X-TAOS-Action";

const p = (profile: string) => `/profiles/${encodeURIComponent(profile)}`;

export interface ActionArgs {
  idempotencyKey: string;
  confirm?: string;
  reason?: string;
  /** U5: the target mode typed a second time (`confirm_mode`). */
  confirmMode?: string;
  /**
   * U4a `secret-set`: the value from the dialog's password field. It lives only in this one
   * call's arguments (never in a spec, a query cache or storage).
   */
  secretValue?: string;
}

/** POST one action. Never retried automatically: a resend is the operator's decision (same key). */
export function postAction(profile: string, name: ActionName, args: ActionArgs, params: Record<string, unknown> = {}): Promise<Result<ActionResult>> {
  const body: Record<string, unknown> = { ...params, idempotency_key: args.idempotencyKey };
  if (args.confirm !== undefined) body.confirm = args.confirm;
  if (args.reason !== undefined) body.reason = args.reason;
  if (args.confirmMode !== undefined) body.confirm_mode = args.confirmMode;
  if (args.secretValue !== undefined) body.value = args.secretValue;
  return request<ActionResult>(
    `${p(profile)}/actions/${name}`,
    { method: "POST", headers: { "Content-Type": "application/json", [ACTION_HEADER]: "1" }, body: JSON.stringify(body) },
    { retryBusy: false },
  );
}

/** Drops undefined values so optional keys are left out of the body entirely. */
const defined = (o: Record<string, unknown>) => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined && v !== ""));

export interface BacktestParams {
  strategy: string;
  mode: "run" | "walkforward";
  from: string;
  to: string;
  fee_bps?: string;
  slippage_bps?: string;
  train?: string;
  test?: string;
  /** U4b: backtest a stored version's exact content. */
  version_id?: number;
}

export const apiU3 = {
  actions: (profile: string) => get<ActionsInfo>(`${p(profile)}/actions`),
  kill: (profile: string, venue: string | null, x: ActionArgs) => postAction(profile, "kill", x, defined({ venue: venue ?? undefined })),
  panic: (profile: string, venue: string | null, x: ActionArgs) => postAction(profile, "panic", x, defined({ venue: venue ?? undefined })),
  resume: (profile: string, venue: string | null, x: ActionArgs) => postAction(profile, "resume", x, defined({ venue: venue ?? undefined })),
  strategyPause: (profile: string, strategy: string, x: ActionArgs) => postAction(profile, "strategy-pause", x, { strategy }),
  strategyUnpause: (profile: string, strategy: string, x: ActionArgs) => postAction(profile, "strategy-unpause", x, { strategy }),
  pipelineRun: (profile: string, pipeline: string, x: ActionArgs) => postAction(profile, "pipeline-run", x, { pipeline }),
  backtest: (profile: string, b: BacktestParams, x: ActionArgs) => postAction(profile, "backtest", x, defined({ ...b })),
  backtestCancel: (profile: string, jobId: string, x: ActionArgs) => postAction(profile, "backtest-cancel", x, { job_id: jobId }),
  memoryAccept: (profile: string, proposal: MemoryProposal, x: ActionArgs) => postAction(profile, "memory-accept", x, { proposal_id: proposal.id, check: proposal.check }),
  memoryReject: (profile: string, proposal: MemoryProposal, x: ActionArgs) => postAction(profile, "memory-reject", x, { proposal_id: proposal.id }),
  chat: (profile: string, text: string, x: ActionArgs) => postAction(profile, "chat", x, { text }),
  chatNew: (profile: string, x: ActionArgs) => postAction(profile, "chat-new", x),

  backtests: (profile: string, a: PageArgs & { strategy?: string } = {}) => getPage<BacktestJob>(`${p(profile)}/backtests`, { ...a }),
  backtestDetail: (profile: string, id: string) => get<BacktestDetail>(`${p(profile)}/backtests/${encodeURIComponent(id)}`),
  memoryProposals: (profile: string) => get<MemoryProposal[]>(`${p(profile)}/agent/memory/proposals`),
  chatTurns: (profile: string, a: PageArgs = {}) => getPage<ChatTurn>(`${p(profile)}/chat/turns`, { ...a }),
  /** Long-poll: answers when the turn finished or after `wait` seconds (0..25). */
  chatTurn: (profile: string, id: string, wait = 25) => get<ChatTurn>(`${p(profile)}/chat/turns/${encodeURIComponent(id)}`, { wait }),
};
