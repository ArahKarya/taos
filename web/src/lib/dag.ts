/**
 * Lays a pipeline run's task DAG out as terminal tree rows: tasks sorted by depth (longest path
 * from a root), indented per level, with join nodes (several dependencies) naming their inputs.
 * Cycles or unknown dependencies never loop: unknown deps are ignored, a cycle stops at depth.
 */
export interface DagNode {
  key: string;
  deps: readonly string[];
}

export interface DagRow<T extends DagNode> {
  node: T;
  depth: number;
  /** "", "└─ " or "├─ " style prefix, already indented. */
  prefix: string;
  /** Dependencies shown next to a join node (more than one input). */
  joins: string[];
}

export function dagDepths(nodes: readonly DagNode[]): Map<string, number> {
  const byKey = new Map(nodes.map((n) => [n.key, n]));
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const visit = (key: string): number => {
    const known = depth.get(key);
    if (known !== undefined) return known;
    if (visiting.has(key)) return 0;
    visiting.add(key);
    const node = byKey.get(key);
    const deps = (node?.deps ?? []).filter((d) => byKey.has(d) && d !== key);
    const d = deps.length === 0 ? 0 : 1 + Math.max(...deps.map(visit));
    visiting.delete(key);
    depth.set(key, d);
    return d;
  };
  for (const n of nodes) visit(n.key);
  return depth;
}

export function dagRows<T extends DagNode>(nodes: readonly T[]): DagRow<T>[] {
  const depth = dagDepths(nodes);
  const order = new Map(nodes.map((n, i) => [n.key, i]));
  const sorted = [...nodes].sort((a, b) => (depth.get(a.key) ?? 0) - (depth.get(b.key) ?? 0) || (order.get(a.key) ?? 0) - (order.get(b.key) ?? 0));
  const known = new Set(nodes.map((n) => n.key));
  return sorted.map((node, i) => {
    const d = depth.get(node.key) ?? 0;
    const next = sorted[i + 1];
    const lastAtDepth = !next || (depth.get(next.key) ?? 0) !== d;
    const prefix = d === 0 ? "" : `${"   ".repeat(d - 1)}${lastAtDepth ? "└─ " : "├─ "}`;
    const deps = node.deps.filter((x) => known.has(x));
    return { node, depth: d, prefix, joins: deps.length > 1 ? [...deps] : [] };
  });
}
