/**
 * U3 write actions and the reads that support them. Every POST carries the action header, JSON,
 * same-origin credentials and the caller's idempotency key (one key per operator intent).
 */
import { get, getPage, request, type Result } from "./client";
import type { PageArgs } from "./endpoints";
import type { Page } from "./types";
import type { ActionResult, ActionState, BacktestJob, BacktestLimits, ChatMessage, ChatState, FeeToWaive, KillBody, MemoryProposal } from "./typesU3";

export const ACTION_HEADER = "X-TAOS-Action";

const p = (profile: string) => `/profiles/${encodeURIComponent(profile)}`;
const a = (profile: string) => `${p(profile)}/actions`;

export interface ActionArgs {
  idempotencyKey: string;
  confirm?: string;
  reason?: string;
}

/** POST an action. Never retried automatically: a retry is the operator's decision (same key). */
export function postAction(path: string, args: ActionArgs, body: Record<string, unknown> = {}): Promise<Result<ActionResult>> {
  const payload: Record<string, unknown> = { ...body, idempotency_key: args.idempotencyKey };
  if (args.confirm !== undefined) payload.confirm = args.confirm;
  if (args.reason !== undefined) payload.reason = args.reason;
  return request<ActionResult>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", [ACTION_HEADER]: "1", "Idempotency-Key": args.idempotencyKey },
    body: JSON.stringify(payload),
  }, { retryBusy: false });
}

export const apiU3 = {
  actionState: (profile: string) => get<ActionState>(`${a(profile)}/state`),
  kill: (profile: string, body: KillBody, x: ActionArgs) => postAction(`${a(profile)}/kill`, x, { ...body }),
  panic: (profile: string, body: KillBody, x: ActionArgs) => postAction(`${a(profile)}/panic`, x, { ...body }),
  resume: (profile: string, body: KillBody, x: ActionArgs) => postAction(`${a(profile)}/resume`, x, { ...body }),
  strategyPause: (profile: string, name: string, x: ActionArgs) => postAction(`${a(profile)}/strategies/${encodeURIComponent(name)}/pause`, x),
  strategyResume: (profile: string, name: string, x: ActionArgs) => postAction(`${a(profile)}/strategies/${encodeURIComponent(name)}/resume`, x),
  pipelineRun: (profile: string, name: string, x: ActionArgs) => postAction(`${a(profile)}/pipeline/runs`, x, { name }),
  backtestStart: (profile: string, body: { strategy: string; from: string; to: string; timeframe?: string }, x: ActionArgs) => postAction(`${a(profile)}/backtests`, x, { ...body }),
  backtestCancel: (profile: string, id: string, x: ActionArgs) => postAction(`${a(profile)}/backtests/${encodeURIComponent(id)}/cancel`, x),
  memoryDecide: (profile: string, id: string, decision: "accept" | "reject", x: ActionArgs) => postAction(`${a(profile)}/memory/proposals/${encodeURIComponent(id)}/${decision}`, x),
  feeWaive: (profile: string, txId: string, x: ActionArgs) => postAction(`${a(profile)}/tx-fees/${encodeURIComponent(txId)}/waive`, x),

  backtests: (profile: string, args: PageArgs & { strategy?: string } = {}) => getPage<BacktestJob>(`${p(profile)}/backtests`, { ...args }),
  backtest: (profile: string, id: string) => get<BacktestJob>(`${p(profile)}/backtests/${encodeURIComponent(id)}`),
  backtestLimits: (profile: string) => get<BacktestLimits>(`${p(profile)}/backtests/limits`),
  memoryProposals: (profile: string) => get<MemoryProposal[]>(`${p(profile)}/agent/memory/proposals`),
  feesToWaive: (profile: string) => get<FeeToWaive[]>(`${p(profile)}/tx-fees/unwaived`),
  chatHistory: (profile: string, args: PageArgs = {}) => getPage<ChatMessage>(`${p(profile)}/agent/chat`, { ...args }) as Promise<Page<ChatMessage>>,
  chatState: (profile: string) => get<ChatState>(`${p(profile)}/agent/chat/state`),
  chatPath: (profile: string) => `${a(profile)}/chat`,
};
