import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { api } from "../../src/api/endpoints";
import type { Alert } from "../../src/api/types";
import { alertText, isKnownAlert } from "../../src/lib/alerts";
import { server } from "./setup";
import overview from "../../mock/fixtures/overview.json";
import risk from "../../mock/fixtures/risk.json";
import { limitNote } from "../../src/views/risk/RiskView";
import type { RiskLimit } from "../../src/api/types";

const base: Alert = { code: "", severity: "warning", message: "English fallback.", venue: null, symbol: null, age_s: null, count: null, value: null, limit: null, mode: null };
const a = (code: string, f: Partial<Alert> = {}): Alert => ({ ...base, code, ...f });

describe("alerts render in Indonesian from code + fields", () => {
  const cases: [Alert, RegExp][] = [
    [a("kill_switch_active", { mode: "kill" }), /^Kill switch KILL aktif untuk seluruh profil/],
    [a("kill_switch_active", { mode: "panic", venue: "hl" }), /Kill switch PANIC aktif di venue hl/],
    [a("unprotected_position", { venue: "paper", symbol: "BTC/USDT" }), /Posisi BTC\/USDT di paper tidak punya stop loss/],
    [a("reconciliation_mismatch", { venue: "paper", count: 2, mode: "mismatch" }), /Rekonsiliasi terakhir paper tidak cocok \(2 selisih\)/],
    [a("reconciliation_mismatch", { venue: "paper", count: 1, mode: "error" }), /Rekonsiliasi terakhir paper gagal \(1 masalah\)/],
    [a("reconciliation_stale", { venue: "paper", age_s: 7200, limit: "300" }), /paper terakhir 2j 0m lalu, lebih lama dari batas 5m/],
    [a("reconciliation_missing"), /belum pernah ada rekonsiliasi/],
    [a("unbooked_tx_fee", { venue: "paper", count: 1 }), /1 fee transaksi di paper belum dibukukan.*R5/],
    [a("daemon_down"), /Daemon tidak berjalan/],
    [a("stale_pnl", { age_s: 84509, limit: "600" }), /Snapshot PnL terakhir 23j 28m lalu \(batas 10m\)/],
    [a("stale_quote", { symbol: "ETH/USDT", age_s: 42, limit: "10" }), /Harga ETH\/USDT dari daemon sudah 42s \(batas 10s\)/],
    [a("llm_budget_exhausted", { value: "5.0123", limit: "5" }), /habis: 5\.0123 dari 5\.0000 USD/],
    [a("daily_loss_near_limit", { value: "2.456", limit: "3" }), /Rugi harian 2\.46% mendekati batas 3\.0% \(R15\)/],
    [a("strategy_load_errors", { count: 3 }), /^3 berkas strategi gagal dimuat/],
  ];
  for (const [alert, re] of cases) {
    it(`${alert.code} ${alert.mode ?? ""}`, () => {
      expect(isKnownAlert(alert.code)).toBe(true);
      expect(alertText(alert)).toMatch(re);
    });
  }

  it("falls back to the server message for unknown codes, never dropping the alert", () => {
    expect(isKnownAlert("brand_new_code")).toBe(false);
    expect(alertText(a("brand_new_code", { message: "Something new happened." }))).toBe("Something new happened.");
  });

  it("every code in the contract fixture is translated", () => {
    for (const alert of overview.data.alerts as Alert[]) expect(isKnownAlert(alert.code)).toBe(true);
  });
});

describe("503 busy is retried quietly", () => {
  it("retries with Retry-After and succeeds", async () => {
    let calls = 0;
    server.use(
      http.get("*/api/v1/session", () => {
        calls += 1;
        if (calls <= 2) return HttpResponse.json({ ok: false, error: { code: "busy", message: "busy" } }, { status: 503, headers: { "Retry-After": "0" } });
        return undefined;
      }),
    );
    const { data } = await api.session();
    expect(data.auth).toBe("tailnet");
    expect(calls).toBe(3);
  });

  it("gives up after the capped attempts", async () => {
    let calls = 0;
    server.use(
      http.get("*/api/v1/session", () => {
        calls += 1;
        return HttpResponse.json({ ok: false, error: { code: "busy", message: "busy" } }, { status: 503, headers: { "Retry-After": "0" } });
      }),
    );
    await expect(api.session()).rejects.toMatchObject({ status: 503, code: "busy" });
    expect(calls).toBe(5);
  });

  it("does not retry other 503s", async () => {
    let calls = 0;
    server.use(
      http.get("*/api/v1/session", () => {
        calls += 1;
        return HttpResponse.json({ ok: false, error: { code: "unavailable", message: "x" } }, { status: 503 });
      }),
    );
    await expect(api.session()).rejects.toMatchObject({ code: "unavailable" });
    expect(calls).toBe(1);
  });
});

describe("risk notes", () => {
  it("translates by note_code and falls back to the text", () => {
    const rows = risk.data.limits as RiskLimit[];
    const live = rows.find((r) => r.note_code === "needs_live_prices") as RiskLimit;
    expect(limitNote(live)).toBe("butuh harga live; dijaga daemon");
    expect(limitNote({ ...live, note_code: "other_code", note: "Server text." })).toBe("Server text.");
    expect(limitNote({ ...live, note_code: null, note: null })).toBeNull();
  });
});
