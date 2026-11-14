import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { fmtTokens } from "../../src/lib/decimal";

describe("LLM token usage (operator 14 Nov: the local gateway is free, so cost stays 0)", () => {
  it("formats token counts compactly", () => {
    expect(fmtTokens(0)).toBe("0");
    expect(fmtTokens(950)).toBe("950");
    expect(fmtTokens(97658)).toBe("97,7\u00a0rb"); // spasi tak-putus: angka dan satuan tidak terpisah baris
    expect(fmtTokens(1016882)).toBe("1,02\u00a0jt");
    expect(fmtTokens(undefined)).toBe("-");
  });

  it("the LLM panel of the overview shows today's tokens next to the budget", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <PrefsProvider>
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={["/"]}>
            <App />
          </MemoryRouter>
        </QueryClientProvider>
      </PrefsProvider>,
    );
    const rows = await screen.findByTestId("llm-tokens");
    expect(rows).toHaveTextContent(/Token masuk\s*10/);
    expect(rows).toHaveTextContent(/Token keluar\s*10/);
    expect(rows).toHaveTextContent(/Panggilan\s*1/);
  });
});
