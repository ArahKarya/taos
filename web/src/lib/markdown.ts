/**
 * A small, safe Markdown subset for strategy playbooks. It parses to plain data; the React
 * renderer (ui/Markdown.tsx) turns that into elements, so every character of the source ends up
 * as escaped text. Raw HTML is never interpreted (`<b>` shows as the four characters `<b>`), and
 * links become text plus their target shown as text, never a clickable element.
 *
 * Supported: ATX headings (#..######), paragraphs, `-`/`*`/`+` and `1.` lists (nesting by
 * indentation), fenced code blocks (``` or ~~~), block quotes, horizontal rules, simple pipe
 * tables, and inline `code`, **bold**, *italic* / _italic_, [text](url), <autolinks>.
 */

export type Inline =
  | { t: "text"; v: string }
  | { t: "code"; v: string }
  | { t: "strong"; c: Inline[] }
  | { t: "em"; c: Inline[] }
  | { t: "link"; c: Inline[]; href: string };

export interface ListItem {
  c: Inline[];
  sub: Block[];
}

export type Block =
  | { t: "h"; level: number; c: Inline[] }
  | { t: "p"; c: Inline[] }
  | { t: "code"; lang: string; v: string }
  | { t: "quote"; c: Block[] }
  | { t: "ul"; items: ListItem[] }
  | { t: "ol"; start: number; items: ListItem[] }
  | { t: "hr" }
  | { t: "table"; head: Inline[][]; rows: Inline[][][] };

/** Hard caps so a huge or hostile file cannot stall the page. */
export const MAX_SOURCE_CHARS = 200_000;
const MAX_DEPTH = 8;

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)/;
const HEADING = /^ {0,3}(#{1,6})(?:\s+(.*?))?\s*#*\s*$/;
const HR = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
const BULLET = /^(\s*)([-*+])\s+(.*)$/;
const ORDERED = /^(\s*)(\d{1,9})[.)]\s+(.*)$/;
const QUOTE = /^ {0,3}>\s?(.*)$/;
const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function indentOf(line: string): number {
  const m = /^(\s*)/.exec(line);
  return (m?.[1] ?? "").replace(/\t/g, "    ").length;
}

function isBlank(line: string): boolean {
  return line.trim() === "";
}

function startsBlock(line: string): boolean {
  return FENCE.test(line) || HEADING.test(line) || HR.test(line) || BULLET.test(line) || ORDERED.test(line) || QUOTE.test(line);
}

function splitRow(line: string): string[] {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
  return s.split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, "|"));
}

export function parseInline(src: string, depth = 0): Inline[] {
  const out: Inline[] = [];
  let buf = "";
  const flush = () => {
    if (buf) out.push({ t: "text", v: buf });
    buf = "";
  };
  let i = 0;
  while (i < src.length) {
    const ch = src[i] as string;
    if (ch === "\\" && i + 1 < src.length && /[\\`*_[\]()<>#|!-]/.test(src[i + 1] as string)) {
      buf += src[i + 1];
      i += 2;
      continue;
    }
    if (ch === "`") {
      const run = /^`+/.exec(src.slice(i))?.[0] ?? "`";
      const end = src.indexOf(run, i + run.length);
      if (end > 0) {
        flush();
        out.push({ t: "code", v: src.slice(i + run.length, end).replace(/^ (.+) $/, "$1") });
        i = end + run.length;
        continue;
      }
    }
    if (depth < MAX_DEPTH && (ch === "*" || ch === "_")) {
      const double = src[i + 1] === ch;
      const marker = double ? ch + ch : ch;
      const end = src.indexOf(marker, i + marker.length);
      const inner = end > 0 ? src.slice(i + marker.length, end) : "";
      // Intra-word underscores (snake_case names) are not emphasis.
      const wordBefore = ch === "_" && i > 0 && /\w/.test(src[i - 1] as string);
      if (end > 0 && inner.trim() === inner && inner.length > 0 && !wordBefore) {
        flush();
        const c = parseInline(inner, depth + 1);
        out.push(double ? { t: "strong", c } : { t: "em", c });
        i = end + marker.length;
        continue;
      }
    }
    if (ch === "[" && depth < MAX_DEPTH) {
      const close = src.indexOf("](", i + 1);
      const end = close > 0 ? src.indexOf(")", close + 2) : -1;
      if (close > 0 && end > 0) {
        flush();
        const href = src.slice(close + 2, end).trim().split(/\s+/)[0] ?? "";
        out.push({ t: "link", c: parseInline(src.slice(i + 1, close), depth + 1), href });
        i = end + 1;
        continue;
      }
    }
    if (ch === "<") {
      const m = /^<((?:https?|mailto):[^\s<>]+)>/.exec(src.slice(i));
      if (m?.[1]) {
        flush();
        out.push({ t: "link", c: [{ t: "text", v: m[1] }], href: m[1] });
        i += m[0].length;
        continue;
      }
    }
    buf += ch;
    i += 1;
  }
  flush();
  return out;
}

interface Cursor {
  lines: string[];
  i: number;
}

function parseList(cur: Cursor, depth: number): Block {
  const first = cur.lines[cur.i] as string;
  const ordered = !BULLET.test(first) && ORDERED.test(first);
  const baseIndent = indentOf(first);
  const start = ordered ? Number.parseInt(ORDERED.exec(first)?.[2] ?? "1", 10) : 1;
  const items: ListItem[] = [];
  while (cur.i < cur.lines.length) {
    const line = cur.lines[cur.i] as string;
    const m = ordered ? ORDERED.exec(line) : BULLET.exec(line);
    if (!m || indentOf(line) !== baseIndent) break;
    const text: string[] = [m[3] ?? ""];
    cur.i += 1;
    const sub: string[] = [];
    while (cur.i < cur.lines.length) {
      const next = cur.lines[cur.i] as string;
      if (isBlank(next)) {
        const after = cur.lines[cur.i + 1];
        if (after !== undefined && indentOf(after) > baseIndent && !isBlank(after)) {
          sub.push("");
          cur.i += 1;
          continue;
        }
        break;
      }
      const ind = indentOf(next);
      if (ind > baseIndent && (BULLET.test(next) || ORDERED.test(next) || sub.length > 0)) {
        sub.push(next);
      } else if (ind > baseIndent || (!startsBlock(next) && sub.length === 0)) {
        // Lazy continuation of the item's paragraph.
        text.push(next.trim());
      } else {
        break;
      }
      cur.i += 1;
    }
    const subBlocks = sub.length > 0 && depth < MAX_DEPTH ? parseBlocks(dedent(sub), depth + 1) : [];
    items.push({ c: parseInline(text.join(" ")), sub: subBlocks });
  }
  return ordered ? { t: "ol", start, items } : { t: "ul", items };
}

function dedent(lines: string[]): string[] {
  const min = Math.min(...lines.filter((l) => !isBlank(l)).map(indentOf));
  return lines.map((l) => l.replace(/\t/g, "    ").slice(Number.isFinite(min) ? min : 0));
}

function parseBlocks(lines: string[], depth: number): Block[] {
  const cur: Cursor = { lines, i: 0 };
  const blocks: Block[] = [];
  while (cur.i < lines.length) {
    const line = lines[cur.i] as string;
    if (isBlank(line)) {
      cur.i += 1;
      continue;
    }
    const fence = FENCE.exec(line);
    if (fence) {
      const marker = fence[1] as string;
      const body: string[] = [];
      cur.i += 1;
      while (cur.i < lines.length && !(lines[cur.i] as string).trim().startsWith(marker)) {
        body.push(lines[cur.i] as string);
        cur.i += 1;
      }
      cur.i += 1;
      blocks.push({ t: "code", lang: fence[2] ?? "", v: body.join("\n") });
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ t: "h", level: (heading[1] ?? "#").length, c: parseInline(heading[2] ?? "") });
      cur.i += 1;
      continue;
    }
    if (HR.test(line)) {
      blocks.push({ t: "hr" });
      cur.i += 1;
      continue;
    }
    if (QUOTE.test(line)) {
      const body: string[] = [];
      while (cur.i < lines.length && QUOTE.test(lines[cur.i] as string)) {
        body.push(QUOTE.exec(lines[cur.i] as string)?.[1] ?? "");
        cur.i += 1;
      }
      blocks.push({ t: "quote", c: depth < MAX_DEPTH ? parseBlocks(body, depth + 1) : [{ t: "p", c: [{ t: "text", v: body.join(" ") }] }] });
      continue;
    }
    if (BULLET.test(line) || ORDERED.test(line)) {
      blocks.push(parseList(cur, depth));
      continue;
    }
    const next = lines[cur.i + 1];
    if (line.includes("|") && next !== undefined && TABLE_SEP.test(next)) {
      const head = splitRow(line).map((c) => parseInline(c));
      cur.i += 2;
      const rows: Inline[][][] = [];
      while (cur.i < lines.length && (lines[cur.i] as string).includes("|") && !isBlank(lines[cur.i] as string)) {
        rows.push(splitRow(lines[cur.i] as string).map((c) => parseInline(c)));
        cur.i += 1;
      }
      blocks.push({ t: "table", head, rows });
      continue;
    }
    const para: string[] = [];
    while (cur.i < lines.length && !isBlank(lines[cur.i] as string) && (para.length === 0 || !startsBlock(lines[cur.i] as string))) {
      para.push((lines[cur.i] as string).trim());
      cur.i += 1;
    }
    blocks.push({ t: "p", c: parseInline(para.join(" ")) });
  }
  return blocks;
}

export function parseMarkdown(source: string): Block[] {
  const text = source.length > MAX_SOURCE_CHARS ? source.slice(0, MAX_SOURCE_CHARS) : source;
  return parseBlocks(text.replace(/\r\n?/g, "\n").split("\n"), 0);
}

/** Plain text of inline nodes (headings as accessible names, tests). */
export function inlineText(nodes: readonly Inline[]): string {
  return nodes.map((n) => (n.t === "text" || n.t === "code" ? n.v : inlineText(n.c))).join("");
}
