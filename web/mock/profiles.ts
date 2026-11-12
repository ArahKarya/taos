/**
 * Invented mock profiles. All names, prices and amounts are made up; shapes follow the U1
 * contract fixtures (web/mock/fixtures, copied from tests/fixtures/ui_api on feat/ui-api).
 */
import type { KillSwitch, Mode, Venue } from "../src/api/types";

export interface SymbolDef {
  symbol: string;
  venue: string;
  price: string;
  tick: string;
  dp: number;
}

export interface ProfileDef {
  name: string;
  mode: Mode;
  base: string;
  seed: number;
  venues: Venue[];
  symbols: SymbolDef[];
  equityStart: string;
  dailyLossLimit: string;
  ddLimit: string;
  kill: KillSwitch;
  daemonRunning: boolean;
  strategies: string[];
}

export const PROFILES: ProfileDef[] = [
  {
    name: "demo",
    mode: "paper",
    base: "USDT",
    seed: 7,
    venues: [{ name: "paper", type: "paper", market: "spot", exchange: "binance", testnet: false }],
    symbols: [
      { symbol: "BTC/USDT", venue: "paper", price: "67420.5", tick: "0.1", dp: 1 },
      { symbol: "ETH/USDT", venue: "paper", price: "3184.22", tick: "0.01", dp: 2 },
      { symbol: "SOL/USDT", venue: "paper", price: "148.37", tick: "0.01", dp: 2 },
    ],
    equityStart: "10000",
    dailyLossLimit: "3",
    ddLimit: "10",
    kill: { active: false, global: null, venues: {} },
    daemonRunning: true,
    strategies: ["momentum", "mean-revert"],
  },
  {
    name: "hl-micro",
    mode: "live_micro",
    base: "USDC",
    seed: 19,
    venues: [{ name: "hl", type: "ccxt", market: "perp", exchange: "hyperliquid", testnet: false }],
    symbols: [
      { symbol: "ETH/USDC:USDC", venue: "hl", price: "3183.9", tick: "0.1", dp: 1 },
      { symbol: "BTC/USDC:USDC", venue: "hl", price: "67401", tick: "1", dp: 0 },
    ],
    equityStart: "250",
    dailyLossLimit: "2",
    ddLimit: "8",
    kill: { active: true, global: null, venues: { hl: "kill" } },
    daemonRunning: true,
    strategies: ["funding-carry"],
  },
  {
    name: "spot-live",
    mode: "live",
    base: "IDR",
    seed: 31,
    venues: [{ name: "indodax", type: "ccxt", market: "spot", exchange: "indodax", testnet: false }],
    symbols: [{ symbol: "BTC/IDR", venue: "indodax", price: "1068420000", tick: "1000", dp: 0 }],
    equityStart: "15000000",
    dailyLossLimit: "1.5",
    ddLimit: "6",
    kill: { active: false, global: null, venues: {} },
    daemonRunning: false,
    strategies: ["dca-guard"],
  },
  {
    // U5: a shadow profile whose next step (live_micro) applies here, for the promotion flow.
    name: "hl-shadow",
    mode: "shadow",
    base: "USDC",
    seed: 23,
    venues: [{ name: "hl", type: "ccxt", market: "perp", exchange: "hyperliquid", testnet: false }],
    symbols: [{ symbol: "ETH/USDC:USDC", venue: "hl", price: "3184.1", tick: "0.1", dp: 1 }],
    equityStart: "500",
    dailyLossLimit: "2",
    ddLimit: "8",
    kill: { active: false, global: null, venues: {} },
    daemonRunning: true,
    strategies: ["ema-trend"],
  },
];

export const MOCK_TOKEN = "demo-token-not-a-secret";
export const MOCK_TOKEN_SINGLE = "demo-token-paper-only";
