#!/usr/bin/env node
/**
 * Licence gate (TAOS forbids GPL/LGPL/AGPL).
 *  - Runtime dependencies (shipped in the bundle): MIT, Apache-2.0, BSD, ISC, 0BSD, OFL only.
 *  - Dev/build tooling (never shipped): additionally permissive data/tool licences, and MPL-2.0
 *    for lightningcss only (Tailwind v4's CSS compiler; file-level copyleft, not bundled).
 * Any GPL/LGPL/AGPL anywhere fails. Uses `pnpm licenses list --json` (offline).
 */
import { execFileSync } from "node:child_process";

const RUNTIME = new Set(["MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "0BSD", "OFL-1.1"]);
const DEV = new Set([...RUNTIME, "CC0-1.0", "CC-BY-4.0", "BlueOak-1.0.0", "Python-2.0", "Unlicense"]);
const DEV_EXCEPTIONS = [{ licence: "MPL-2.0", name: /^lightningcss(-.+)?$/ }];
const FORBIDDEN = /\b(A?GPL|LGPL)/i;

function acceptable(expr, allowed) {
  const cleaned = String(expr).replace(/[()]/g, " ").trim();
  if (FORBIDDEN.test(cleaned) && !/\bOR\b/i.test(cleaned)) return false;
  if (/\bAND\b/i.test(cleaned)) return cleaned.split(/\s+AND\s+/i).every((p) => acceptable(p, allowed));
  return cleaned.split(/\s+OR\s+/i).some((p) => allowed.has(p.trim()));
}

function list(prod) {
  const args = ["licenses", "list", "--json", ...(prod ? ["--prod"] : [])];
  return JSON.parse(execFileSync("pnpm", args, { encoding: "utf8", maxBuffer: 64 * 1024 * 1024 }));
}

const bad = [];
const runtime = list(true);
for (const [licence, pkgs] of Object.entries(runtime)) {
  if (!acceptable(licence, RUNTIME)) for (const p of pkgs) bad.push(`runtime ${p.name} (${licence})`);
}
const all = list(false);
for (const [licence, pkgs] of Object.entries(all)) {
  for (const p of pkgs) {
    if (acceptable(licence, DEV)) continue;
    if (DEV_EXCEPTIONS.some((e) => e.licence === licence && e.name.test(p.name))) continue;
    bad.push(`dev ${p.name} (${licence})`);
  }
}

const fmt = (o) => Object.entries(o).map(([l, p]) => `${l}: ${p.length}`).join(", ");
console.log(`runtime licences: ${fmt(runtime)}`);
console.log(`all licences:     ${fmt(all)}`);
if (bad.length) {
  console.error(`disallowed licences:\n  ${[...new Set(bad)].join("\n  ")}`);
  process.exit(1);
}
console.log("licence check passed");
