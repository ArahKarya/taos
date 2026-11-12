import { useQuery } from "@tanstack/react-query";
import { ApiError } from "../api/client";
import { apiU3 } from "../api/endpointsU3";
import { useSession } from "../api/queries";
import type { ActionMeta, ActionsInfo, Identity, SessionU3 } from "../api/typesU3";

export interface Actor {
  identity: Identity | null;
  canAct: boolean;
  /** Why acting is off (translate with cannotActText), null when it is on. */
  reasonCode: string | null;
  /** The server's per-action declaration (confirm / reason_required), when loaded. */
  meta: readonly ActionMeta[] | undefined;
  /** Chat availability from the daemon. */
  chat: { available: boolean; reason: string | null };
  loading: boolean;
}

export const actionsKey = (p: string) => ["u3", "actions", p] as const;

/**
 * Pure: the session decides who acts (`can_act`, `act_reason`); the profile's `actions` answer
 * adds the daemon side (UI socket, daemon config). An old server without U3 keys cannot act.
 */
export function actorFrom(session: Partial<SessionU3> | undefined, info?: ActionsInfo | null): Actor {
  const off = { available: false, reason: null };
  if (!session) return { identity: null, canAct: false, reasonCode: null, meta: undefined, chat: off, loading: true };
  const identity = info?.identity ?? session.identity ?? null;
  let reasonCode: string | null = null;
  if (session.can_act !== true) reasonCode = session.act_reason ?? (session.auth === "token" ? "token_mode" : "identity_unavailable");
  else if (!identity) reasonCode = "identity_unavailable";
  else if (info && !info.available) reasonCode = info.reason ?? "daemon_down";
  const canAct = reasonCode === null;
  const chat = info ? { available: canAct && info.chat.available, reason: canAct ? info.chat.reason : reasonCode } : off;
  return { identity, canAct, reasonCode, meta: info?.actions, chat, loading: false };
}

/** Acting identity for `profile` (session + `GET actions`, refreshed every 30 s). */
export function useActor(profile?: string | null): Actor {
  const session = useSession().data?.data as Partial<SessionU3> | undefined;
  const info = useQuery({
    queryKey: actionsKey(profile ?? ""),
    queryFn: () => apiU3.actions(profile as string),
    enabled: !!profile && session?.can_act === true,
    refetchInterval: 30_000,
    retry: (n, e) => !(e instanceof ApiError && e.status < 500) && n < 1,
  });
  // `actions` failing (old server, 404) leaves the session's word: reads-only by default below.
  const unknown = !!profile && session?.can_act === true && info.isError;
  const actor = actorFrom(session, info.data?.data ?? null);
  return unknown ? { ...actor, canAct: false, reasonCode: "daemon_no_ui_socket" } : actor;
}
