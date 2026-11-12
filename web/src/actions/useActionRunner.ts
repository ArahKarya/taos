import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import { useCallback, useRef, useState } from "react";
import { ApiError, type Result } from "../api/client";
import type { ActionArgs } from "../api/endpointsU3";
import type { ActionResult } from "../api/typesU3";
import { keepKeyAfter, newIdempotencyKey } from "../lib/idempotency";

export type Phase =
  | { s: "idle" }
  | { s: "pending" }
  | { s: "ok"; result: ActionResult }
  /** `unknown`: no definitive answer, the next send reuses the key. */
  | { s: "fail"; error: ApiError; unknown: boolean };

export interface Runner {
  phase: Phase;
  /** The key the next (or current) send uses. */
  key: string;
  send: (fields: Omit<ActionArgs, "idempotencyKey">) => Promise<void>;
}

function toApiError(error: unknown): ApiError {
  return error instanceof ApiError ? error : new ApiError(0, "network", "network");
}

/**
 * Runs one operator intent. The key is created with the hook (= when the dialog opens) and kept
 * while the outcome is unknown; a second send while one is in flight is dropped synchronously
 * (a ref, not state, so two clicks in the same frame cannot both pass).
 */
export function useActionRunner(run: (args: ActionArgs) => Promise<Result<ActionResult>>, invalidate: readonly QueryKey[]): Runner {
  const queryClient = useQueryClient();
  const [key, setKey] = useState(newIdempotencyKey);
  const keyRef = useRef(key);
  const inFlight = useRef(false);
  const done = useRef(false);
  const [phase, setPhase] = useState<Phase>({ s: "idle" });

  const send = useCallback(
    async (fields: Omit<ActionArgs, "idempotencyKey">) => {
      if (inFlight.current || done.current) return;
      inFlight.current = true;
      setPhase({ s: "pending" });
      try {
        const { data } = await run({ ...fields, idempotencyKey: keyRef.current });
        done.current = true;
        setPhase({ s: "ok", result: data });
        for (const qkey of invalidate) void queryClient.invalidateQueries({ queryKey: qkey });
      } catch (raw) {
        const error = toApiError(raw);
        const unknown = keepKeyAfter(error.status, error.code);
        if (!unknown) {
          const fresh = newIdempotencyKey();
          keyRef.current = fresh;
          setKey(fresh);
        }
        setPhase({ s: "fail", error, unknown });
        // An unknown outcome may still have acted: refresh what it would have changed.
        if (unknown) for (const qkey of invalidate) void queryClient.invalidateQueries({ queryKey: qkey });
      } finally {
        inFlight.current = false;
      }
    },
    [invalidate, queryClient, run],
  );

  return { phase, key, send };
}
