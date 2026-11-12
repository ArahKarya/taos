import type { Range } from "./types";

export const qk = {
  session: ["session"] as const,
  profiles: ["profiles"] as const,
  overview: (p: string) => ["overview", p] as const,
  equity: (p: string, r: Range) => ["equity", p, r] as const,
  positions: (p: string) => ["positions", p] as const,
  orders: (p: string, s: string) => ["orders", p, s] as const,
  trades: (p: string, s: string, symbol = "", strategy = "") => ["trades", p, s, symbol, strategy] as const,
  kill: (p: string) => ["kill", p] as const,
  fills: (p: string) => ["fills", p] as const,
  decisions: (p: string, o: string) => ["decisions", p, o] as const,
  risk: (p: string) => ["risk", p] as const,
  jobs: (p: string) => ["jobs", p] as const,
  pipeline: (p: string) => ["pipeline", p] as const,
  llm: (p: string, r: Range) => ["llm", p, r] as const,
  strategies: (p: string) => ["strategies", p] as const,
  candles: (p: string, s: string, tf: string) => ["candles", p, s, tf] as const,
};
