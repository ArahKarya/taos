import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const WEB_ROOT = resolve(import.meta.dirname, "../..");
const ASSETS_DIR = resolve(WEB_ROOT, "public/assets");

describe("app icons and web manifest", () => {
  it("links favicon, apple-touch-icon, and manifest in index.html", () => {
    const html = readFileSync(resolve(WEB_ROOT, "index.html"), "utf-8");
    expect(html).toContain('href="/app/assets/favicon.svg"');
    expect(html).toContain('href="/app/assets/favicon.ico"');
    expect(html).toContain('href="/app/assets/apple-touch-icon.png"');
    expect(html).toContain('href="/app/assets/manifest.json"');
  });

  it("provides SVG, ICO, Apple Touch, and PWA PNG icons in public/assets", () => {
    for (const file of [
      "favicon.svg",
      "favicon.ico",
      "apple-touch-icon.png",
      "icon-192.png",
      "icon-512.png",
      "manifest.json",
    ]) {
      expect(existsSync(resolve(ASSETS_DIR, file)), `${file} should exist`).toBe(true);
    }
  });

  it("defines a valid PWA manifest under /app/", () => {
    const raw = readFileSync(resolve(ASSETS_DIR, "manifest.json"), "utf-8");
    const manifest = JSON.parse(raw) as {
      name: string;
      short_name: string;
      start_url: string;
      icons: Array<{ src: string; sizes: string; type: string; purpose: string }>;
    };
    expect(manifest.short_name).toBe("TAOS");
    expect(manifest.start_url).toBe("/app/");
    expect(manifest.icons.map((i) => i.src)).toEqual([
      "/app/assets/icon-192.png",
      "/app/assets/icon-512.png",
      "/app/assets/favicon.svg",
    ]);
    // Ikon berbingkai dengan sudut transparan: `maskable` akan dipotong Android.
    expect(manifest.icons.every((i) => i.purpose === "any")).toBe(true);
  });
});
