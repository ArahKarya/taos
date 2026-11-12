/** U2 read endpoints. Kept apart from endpoints.ts so they load with the lazy U2 screens only. */
import { get, getPage } from "./client";
import type { PageArgs } from "./endpoints";
import type { Page } from "./types";
import type {
  AgentMemory,
  AgentSession,
  AuditEvent,
  AuditMeta,
  EventSignal,
  LogFilter,
  LogLine,
  LogMeta,
  PipelineRunDetail,
  Research,
  StrategyDetail,
  StrategyLoadError,
} from "./typesU2";

const p = (profile: string) => `/profiles/${encodeURIComponent(profile)}`;

export const apiU2 = {
  logs: (profile: string, a: PageArgs & LogFilter = {}) => getPage<LogLine>(`${p(profile)}/logs`, { ...a }) as Promise<Page<LogLine> & { meta: LogMeta }>,
  audit: (profile: string, a: PageArgs & { kind?: string } = {}) => getPage<AuditEvent>(`${p(profile)}/audit`, { ...a }) as Promise<Page<AuditEvent> & { meta: AuditMeta }>,
  strategy: (profile: string, name: string) => get<StrategyDetail>(`${p(profile)}/strategies/${encodeURIComponent(name)}`),
  strategyErrors: (profile: string) => get<StrategyLoadError[]>(`${p(profile)}/strategy-errors`),
  events: (profile: string, a: PageArgs & { strategy?: string; symbol?: string } = {}) => getPage<EventSignal>(`${p(profile)}/events`, { ...a }),
  research: (profile: string) => get<Research>(`${p(profile)}/research`),
  pipelineRun: (profile: string, runId: string) => get<PipelineRunDetail>(`${p(profile)}/pipeline/runs/${encodeURIComponent(runId)}`),
  agentSessions: (profile: string, a: PageArgs & { origin?: string } = {}) => getPage<AgentSession>(`${p(profile)}/agent/sessions`, { ...a }),
  agentMemory: (profile: string) => get<AgentMemory>(`${p(profile)}/agent/memory`),
};
