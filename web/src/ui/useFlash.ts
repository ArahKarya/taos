import { useEffect, useRef, useState } from "react";
import { toBig } from "../lib/decimal";

/**
 * Returns "flash-up"/"flash-down" for one animation cycle after a decimal value changes.
 * The class only paints a background, so the element never changes size (no layout shift).
 */
export function useFlash(value: string | null | undefined): string {
  const previous = useRef(value);
  const [cls, setCls] = useState("");

  useEffect(() => {
    const before = toBig(previous.current);
    const after = toBig(value);
    previous.current = value;
    if (!before || !after || before.eq(after)) return;
    setCls(after.gt(before) ? "flash-up" : "flash-down");
    const timer = setTimeout(() => setCls(""), 900);
    return () => clearTimeout(timer);
  }, [value]);

  return cls;
}
