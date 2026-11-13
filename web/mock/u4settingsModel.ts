/**
 * U4a mock model: the curated field table of the contract (§1) filled from a mock profile, the
 * known secrets (§4.1) with their shape rules, and the server's classification. All invented.
 */
import Big from "big.js";
import type { FieldValue, SettingsField } from "../src/api/typesU4";
import type { ProfileDef } from "./profiles";
import { autopilotSection } from "./a1";

type F = Omit<SettingsField, "value" | "in_file" | "apply" | "choices" | "min" | "max" | "unit"> & {
  unit?: string | null;
  min?: string | null;
  max?: string | null;
  choices?: string[] | null;
  value: FieldValue;
  in_file?: boolean;
};

const f = (x: F): SettingsField => ({ unit: null, min: null, max: null, choices: null, in_file: true, apply: "restart", ...x });
const pct = (path: string, label: string, value: string, description: string): SettingsField =>
  f({ path, label, kind: "decimal", unit: "pct", min: "0", max: "100", description, direction: "higher_loosens", limit_kind: "risk", value, default: value });

export function sectionsFor(def: ProfileDef): { key: string; title: string; fields: SettingsField[] }[] {
  const perp = def.venues.some((v) => v.market === "perp");
  const risk: SettingsField[] = [
    pct("risk.max_order_pct", "Max order size", "2", "ukuran order maks, % ekuitas (R8)"),
    pct("risk.max_asset_exposure_pct", "Max asset exposure", "20", "eksposur maks per aset, % ekuitas (R9)"),
    pct("risk.max_gross_exposure_pct", "Max gross exposure", "60", "eksposur bruto maks, % ekuitas (R10)"),
    pct("risk.max_risk_per_trade_pct", "Max risk per trade", "1", "rugi maks bila stop kena, % ekuitas (R11)"),
    pct("risk.daily_loss_pct", "Daily loss limit", def.dailyLossLimit, "rugi harian maks sebelum kill otomatis (R15)"),
    pct("risk.max_drawdown_pct", "Max drawdown", def.ddLimit, "drawdown maks dari puncak (R16)"),
    ...(perp ? [f({ path: "risk.max_leverage", label: "Max leverage", kind: "decimal", unit: "x", min: "1", max: "20", description: "leverage maks perp (R12)", direction: "higher_loosens", limit_kind: "risk", value: "3", default: "3" })] : []),
    f({ path: "risk.min_stop_atr_mult", label: "Min stop distance", kind: "decimal", unit: "x_atr", min: "0", max: null, description: "jarak stop minimum dalam kelipatan ATR", direction: "lower_loosens", limit_kind: "risk", value: "1", default: "1", in_file: false }),
    f({ path: "risk.max_price_age_s", label: "Max price age", kind: "int", unit: "s", min: "1", max: "300", description: "harga lebih tua dari ini ditolak (R3)", direction: "higher_loosens", limit_kind: "risk", value: 10, default: 10, in_file: false }),
    f({ path: "risk.transient_cooldown_s", label: "Transient cooldown", kind: "int", unit: "s", min: "0", max: "3600", description: "jeda setelah galat venue sementara", direction: "lower_loosens", limit_kind: "risk", value: 60, default: 60, in_file: false }),
    f({ path: "risk.max_orders_per_day", label: "Max orders per day", kind: "int", unit: "per_day", min: "1", max: null, description: "laju order maks per hari (R14)", direction: "higher_loosens", limit_kind: "risk", value: 100, default: 100, in_file: false }),
    f({ path: "risk.require_stop_loss", label: "Stop loss required", kind: "bool", description: "setiap order pembuka wajib punya stop loss", direction: "false_loosens", limit_kind: "risk", value: true, default: true, in_file: false }),
  ];
  const venues = def.venues.map((v) =>
    f({ path: `risk.allowlist.${v.name}`, label: `Allowlist ${v.name}`, kind: "symbols", description: "simbol yang boleh ditradingkan per venue", direction: "add_loosens", limit_kind: "risk", value: def.symbols.filter((s) => s.venue === v.name).map((s) => s.symbol), default: null }),
  );
  return [
    { key: "capital", title: "Capital", fields: [f({ path: "equity_allocation", label: "Equity allocation", kind: "decimal", unit: "quote", min: "0", description: "modal yang dialokasikan ke profil ini", direction: "higher_loosens", limit_kind: "risk", value: def.equityStart, default: def.equityStart })] },
    { key: "risk", title: "Risk limits", fields: risk },
    { key: "allowlist", title: "Allowlist", fields: venues },
    {
      key: "budget",
      title: "Budget",
      fields: [
        f({ path: "llm.research_budget_usd", label: "Research budget", kind: "decimal", unit: "usd_per_day", min: "0", description: "budget LLM riset per hari", direction: "higher_loosens", limit_kind: "budget", value: "2", default: "2" }),
        f({ path: "pipeline.live_budget_share", label: "Pipeline live budget share", kind: "decimal", unit: "share", min: "0", max: "1", description: "porsi budget live yang boleh dipakai pipeline", direction: "higher_loosens", limit_kind: "budget", value: "0.3", default: "0.3", in_file: false }),
      ],
    },
    {
      key: "agent",
      title: "Agent",
      fields: [f({ path: "agent.max_iterations", label: "Max iterations", kind: "int", unit: "count", min: "1", max: "50", description: "iterasi maks per giliran agent", direction: "neutral", limit_kind: "none", value: 20, default: 20, in_file: false })],
    },
    {
      key: "notifications",
      title: "Notifications",
      fields: [
        f({ path: "gateway.telegram.notify_level", label: "Notify level", kind: "enum", choices: ["all", "trades", "errors", "none"], description: "all, trades, errors, atau none", direction: "order_loosens", limit_kind: "monitoring", value: "trades", default: "trades", in_file: false }),
        f({ path: "gateway.telegram.daily_summary_at", label: "Daily summary at", kind: "time", description: "jam ringkasan harian (WIB)", direction: "neutral", limit_kind: "none", value: "07:00", default: "07:00" }),
      ],
    },
    {
      key: "shutdown",
      title: "Shutdown",
      fields: [f({ path: "shutdown.cancel_open_entries", label: "Cancel open entries", kind: "bool", description: "batalkan order pembuka saat daemon berhenti", direction: "false_loosens", limit_kind: "risk", value: true, default: true, in_file: false })],
    },
    autopilotSection(def),
  ];
}

export const CLI_ONLY = ["mode", "venues", "signer", "dashboard", "webhook", "scheduler", "marketdata", "research", "memory", "llm.provider", "llm.model"];

export const KNOWN_SECRETS: { name: string; format: string; features: string[] }[] = [
  { name: "ANTHROPIC_API_KEY", format: "anthropic_key", features: ["llm_anthropic"] },
  { name: "OPENAI_API_KEY", format: "token", features: ["llm_openai"] },
  { name: "BINANCE_API_KEY", format: "binance_key", features: ["venue_binance"] },
  { name: "BINANCE_API_SECRET", format: "binance_key", features: ["venue_binance"] },
  { name: "TELEGRAM_BOT_TOKEN", format: "telegram_token", features: ["telegram"] },
  { name: "GITHUB_TOKEN", format: "github_token", features: ["research_github"] },
  { name: "BRAVE_API_KEY", format: "token", features: ["research_brave"] },
  { name: "HYPERLIQUID_ACCOUNT_ADDRESS", format: "evm_address", features: ["venue_hyperliquid"] },
  { name: "HYPERLIQUID_API_WALLET_KEY", format: "hex_key", features: ["venue_hyperliquid"] },
  { name: "SOLANA_RPC_URL", format: "https_url", features: ["solana_rpc"] },
  { name: "HEARTBEAT_URL", format: "https_url", features: ["heartbeat"] },
  { name: "WEBHOOK_SECRET", format: "shared_secret", features: ["webhook"] },
];

const SHAPES: Record<string, [RegExp, string]> = {
  anthropic_key: [/^sk-ant-[A-Za-z0-9_-]{20,200}$/, "must start with sk-ant- followed by 20..200 letters, digits, _ or -"],
  token: [/^[A-Za-z0-9_.-]{20,200}$/, "must be 20..200 letters, digits, _ . or -"],
  binance_key: [/^[A-Za-z0-9]{64}$/, "must be 64 letters/digits"],
  telegram_token: [/^\d{5,12}:[A-Za-z0-9_-]{30,50}$/, "must be <digits>:<30..50 characters>"],
  github_token: [/^(ghp_|gho_|ghs_|github_pat_)[A-Za-z0-9_]{20,255}$/, "must start with ghp_/gho_/ghs_/github_pat_"],
  evm_address: [/^0x[0-9a-fA-F]{40}$/, "must be 0x + 40 hex"],
  hex_key: [/^(0x)?[0-9a-fA-F]{64}$/, "must be 64 hex (optional 0x)"],
  https_url: [/^https:\/\/[A-Za-z0-9.-]+(:\d{1,5})?(\/[A-Za-z0-9._~/%-]*)?(\?[A-Za-z0-9._~%=&-]*)?$/, "must be https://host[:port]/path[?query]"],
  shared_secret: [/^[A-Za-z0-9_.~+/-]{32,256}$/, "must be 32..256 of A-Z a-z 0-9 _ . ~ + / -"],
};

/** The rule a value breaks (names the rule, never the value), or null when it is accepted. */
export function secretRuleBroken(name: string, format: string, value: string): string | null {
  if (value.length < 1 || value.length > 512) return `${name} must be 1..512 characters`;
  if (/[\s"'\\#$`]/.test(value) || [...value].some((c) => c.charCodeAt(0) < 32)) return `${name} contains a character that is not allowed`;
  const shape = SHAPES[format];
  if (!shape) return null;
  return shape[0].test(value) ? null : `${name} ${shape[1]}`;
}

export type Direction = "tightens" | "loosens" | "neutral" | "unchanged";

const num = (v: FieldValue): Big | null => (typeof v === "number" ? new Big(v) : typeof v === "string" && /^-?\d+(\.\d+)?$/.test(v) ? new Big(v) : null);

/** Server classification of one scalar change against the FILE value (§3.1 step 3). */
export function directionOf(field: SettingsField, value: FieldValue): Direction {
  const a = num(field.value);
  const b = num(value);
  if (field.kind === "bool") return field.value === value ? "unchanged" : field.direction === "false_loosens" ? (value === false ? "loosens" : "tightens") : field.direction === "true_loosens" ? (value === true ? "loosens" : "tightens") : "neutral";
  if (a && b ? a.eq(b) : field.value === value) return "unchanged";
  if (field.direction === "order_loosens") {
    const order = field.choices ?? [];
    return order.indexOf(String(value)) > order.indexOf(String(field.value)) ? "loosens" : "tightens";
  }
  if (field.direction === "neutral" || !a || !b) return "neutral";
  const up = b.gt(a);
  return field.direction === "lower_loosens" ? (up ? "tightens" : "loosens") : up ? "loosens" : "tightens";
}

/** The value has the JSON type its kind needs (decimals are strings, never numbers). */
export function typeOk(field: SettingsField, value: unknown): boolean {
  switch (field.kind) {
    case "decimal":
      return typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value);
    case "int":
      return typeof value === "number" && Number.isInteger(value);
    case "bool":
      return typeof value === "boolean";
    case "enum":
      return typeof value === "string" && (field.choices ?? []).includes(value);
    case "time":
      return typeof value === "string" && /^([01]\d|2[0-3]):[0-5]\d$/.test(value);
    case "symbols":
      return Array.isArray(value) && value.length <= 50 && value.every((x) => typeof x === "string" && /^[A-Z0-9]+\/[A-Z0-9]+(:[A-Z0-9]+)?$/.test(x)) && new Set(value).size === value.length;
    default:
      return false;
  }
}

/** Range of the schema (out of range = config_invalid, like Pydantic). */
export function inRange(field: SettingsField, value: FieldValue): boolean {
  const n = num(value);
  if (!n) return true;
  if (field.min !== null && n.lt(field.min)) return false;
  return !(field.max !== null && n.gt(field.max));
}
