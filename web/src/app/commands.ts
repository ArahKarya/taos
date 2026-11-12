export interface Command {
  id: string;
  group: string;
  label: string;
  hint?: string;
  run: () => void;
}

/** Case-insensitive subsequence match: "trd" matches "Trading". Returns a score, lower is better. */
export function matchScore(query: string, text: string): number | null {
  const q = query.trim().toLowerCase();
  if (!q) return 0;
  const t = text.toLowerCase();
  const direct = t.indexOf(q);
  if (direct >= 0) return direct;
  let ti = 0;
  let gaps = 0;
  for (const ch of q) {
    const found = t.indexOf(ch, ti);
    if (found < 0) return null;
    gaps += found - ti;
    ti = found + 1;
  }
  return 100 + gaps;
}

export function filterCommands(commands: readonly Command[], query: string): Command[] {
  return commands
    .map((c) => ({ c, score: matchScore(query, `${c.group} ${c.label}`) }))
    .filter((x): x is { c: Command; score: number } => x.score !== null)
    .sort((a, b) => a.score - b.score)
    .map((x) => x.c);
}
