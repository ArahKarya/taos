export type TagKind = "ok" | "fail" | "warn" | "skip" | "info" | "danger" | "off";

const LABEL: Record<TagKind, string> = {
  ok: " OK ",
  fail: "FAIL",
  warn: "WARN",
  skip: "SKIP",
  info: "INFO",
  danger: "CRIT",
  off: " -- ",
};

interface TagProps {
  kind: TagKind;
  /** Overrides the 4-cell label; padded to keep columns aligned. */
  label?: string;
  title?: string;
}

/** `[ OK ]`, `[FAIL]`, `[WARN]`: always 6 cells wide, meaning carried by the text, not only colour. */
export function Tag({ kind, label, title }: TagProps) {
  const text = (label ?? LABEL[kind]).padEnd(4, " ");
  return (
    <span className={`tag tag-${kind}`} title={title}>
      [{text}]
    </span>
  );
}
