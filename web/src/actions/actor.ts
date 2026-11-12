import { useSession } from "../api/queries";
import type { Identity, SessionU3 } from "../api/typesU3";

export interface Actor {
  identity: Identity | null;
  canAct: boolean;
  /** Why acting is off (translate with cannotActText), null when it is on. */
  reasonCode: string | null;
  /** The session has not loaded yet. */
  loading: boolean;
}

/** Pure: the acting identity as the session states it. An old server without U3 cannot act. */
export function actorFrom(session: Partial<SessionU3> | undefined): Actor {
  if (!session) return { identity: null, canAct: false, reasonCode: null, loading: true };
  const identity = session.identity ?? null;
  const canAct = session.can_act === true && identity !== null;
  let reasonCode: string | null = null;
  if (!canAct) reasonCode = session.can_act_code ?? (session.auth === "token" ? "token_mode" : identity ? "actions_disabled" : "no_identity");
  return { identity, canAct, reasonCode, loading: false };
}

export function useActor(): Actor {
  return actorFrom(useSession().data?.data as Partial<SessionU3> | undefined);
}
