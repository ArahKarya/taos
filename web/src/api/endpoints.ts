import { get, getPage, post, type Result } from "./client";
import type {
  CandleSeries,
  Decision,
  EquitySeries,
  Fill,
  Job,
  KillEvent,
  LlmCosts,
  Order,
  Outcome,
  Overview,
  Page,
  Pipeline,
  Position,
  ProfileSummary,
  Range,
  RiskView,
  Session,
  Signal,
  Strategy,
  Trade,
  TradeState,
} from "./types";

const p = (profile: string) => `/profiles/${encodeURIComponent(profile)}`;

export interface PageArgs {
  cursor?: string | null;
  limit?: number;
}

export const api = {
  session: () => get<Session>("/session"),
  profiles: () => get<ProfileSummary[]>("/profiles"),
  login: (token: string) => post<{ profiles: string[] }>("/login", { token }),
  // The server requires a JSON content type (415 otherwise); the body is an empty object.
  logout: () => post<{ logged_out: boolean }>("/logout", {}),
  overview: (profile: string) => get<Overview>(`${p(profile)}/overview`),
  equity: (profile: string, range: Range) => get<EquitySeries>(`${p(profile)}/equity`, { range }),
  positions: (profile: string, a: PageArgs = {}) => getPage<Position>(`${p(profile)}/positions`, { ...a }),
  orders: (profile: string, state: "open" | "all", a: PageArgs = {}) =>
    getPage<Order>(`${p(profile)}/orders`, { state, ...a }),
  trades: (profile: string, state: TradeState, a: PageArgs & { symbol?: string; strategy?: string } = {}) =>
    getPage<Trade>(`${p(profile)}/trades`, { state, ...a }),
  killSwitch: (profile: string, a: PageArgs = {}) => getPage<KillEvent>(`${p(profile)}/kill-switch`, { ...a }),
  fills: (profile: string, a: PageArgs & { symbol?: string } = {}) => getPage<Fill>(`${p(profile)}/fills`, { ...a }),
  decisions: (profile: string, outcome: Outcome | "all", a: PageArgs & { strategy?: string } = {}) =>
    getPage<Decision>(`${p(profile)}/decisions`, { outcome, ...a }),
  strategies: (profile: string, a: PageArgs = {}) => getPage<Strategy>(`${p(profile)}/strategies`, { ...a }),
  signals: (profile: string, a: PageArgs & { strategy?: string } = {}) =>
    getPage<Signal>(`${p(profile)}/signals`, { ...a }),
  jobs: (profile: string, a: PageArgs = {}) => getPage<Job>(`${p(profile)}/jobs`, { ...a }),
  pipeline: (profile: string, a: PageArgs = {}): Promise<Result<Pipeline>> =>
    get<Pipeline>(`${p(profile)}/pipeline`, { ...a }),
  llmCosts: (profile: string, range: Range) => get<LlmCosts>(`${p(profile)}/llm-costs`, { range }),
  risk: (profile: string) => get<RiskView>(`${p(profile)}/risk`),
  candles: (profile: string, symbol: string, timeframe: string, limit = 200) =>
    get<CandleSeries>(`${p(profile)}/candles`, { symbol, timeframe, limit }),
};

export type { Page };
