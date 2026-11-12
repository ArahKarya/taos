import { useMemo, type ReactNode } from "react";
import { parseMarkdown, type Block, type Inline } from "../lib/markdown";

/**
 * Renders the safe Markdown subset of lib/markdown.ts. Only React text nodes are produced (no
 * dangerouslySetInnerHTML), so raw HTML in the source shows as literal text. Links are not
 * clickable: the label is underlined dotted and the target follows as muted text.
 */
function InlineNodes({ nodes }: { nodes: readonly Inline[] }): ReactNode {
  return nodes.map((n, i) => {
    switch (n.t) {
      case "text":
        return n.v;
      case "code":
        return (
          <code key={i} className="md-code">
            {n.v}
          </code>
        );
      case "strong":
        return (
          <strong key={i} className="text-bright">
            <InlineNodes nodes={n.c} />
          </strong>
        );
      case "em":
        return (
          <em key={i}>
            <InlineNodes nodes={n.c} />
          </em>
        );
      case "link":
        return (
          <span key={i} className="md-link">
            <InlineNodes nodes={n.c} />
            {n.href && !(n.c.length === 1 && n.c[0]?.t === "text" && n.c[0].v === n.href) ? <span className="text-muted"> ⟨{n.href}⟩</span> : null}
          </span>
        );
      default:
        return null;
    }
  });
}

function Blocks({ blocks }: { blocks: readonly Block[] }): ReactNode {
  return blocks.map((b, i) => <BlockNode key={i} b={b} />);
}

function BlockNode({ b }: { b: Block }): ReactNode {
  switch (b.t) {
    case "h": {
      // Playbook headings sit below the view's h1 and the pane's h2.
      const Tag = (`h${Math.min(6, b.level + 2)}`) as "h3" | "h4" | "h5" | "h6";
      return (
        <Tag className="md-h">
          <span className="text-muted" aria-hidden="true">
            {"#".repeat(b.level)}{" "}
          </span>
          <InlineNodes nodes={b.c} />
        </Tag>
      );
    }
    case "p":
      return (
        <p className="md-p">
          <InlineNodes nodes={b.c} />
        </p>
      );
    case "code":
      return (
        <pre className="md-pre" tabIndex={0} aria-label={b.lang ? `kode ${b.lang}` : "kode"}>
          <code>{b.v}</code>
        </pre>
      );
    case "quote":
      return (
        <blockquote className="md-quote">
          <Blocks blocks={b.c} />
        </blockquote>
      );
    case "ul":
    case "ol": {
      const items = b.items.map((it, i) => (
        <li key={i}>
          <InlineNodes nodes={it.c} />
          {it.sub.length > 0 ? <Blocks blocks={it.sub} /> : null}
        </li>
      ));
      return b.t === "ul" ? <ul className="md-ul">{items}</ul> : <ol className="md-ol" start={b.start}>{items}</ol>;
    }
    case "hr":
      return <hr className="md-hr" />;
    case "table":
      return (
        <div className="tbl-scroll">
          <table className="tbl md-table">
            <thead>
              <tr>
                {b.head.map((c, i) => (
                  <th key={i} scope="col">
                    <InlineNodes nodes={c} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {b.rows.map((r, i) => (
                <tr key={i}>
                  {r.map((c, j) => (
                    <td key={j}>
                      <InlineNodes nodes={c} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    default:
      return null;
  }
}

export function Markdown({ source }: { source: string }) {
  const blocks = useMemo(() => parseMarkdown(source), [source]);
  return (
    <div className="md">
      <Blocks blocks={blocks} />
    </div>
  );
}
