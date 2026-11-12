import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { ApiError, onForbidden, onUnauthorized } from "../api/client";
import { qk, useSession } from "../api/queries";
import { ActionsProvider } from "../actions/ActionsProvider";
import { LiveProvider } from "../live/LiveProvider";
import { ErrorState, Skeleton } from "../ui/States";
import { Forbidden } from "./Forbidden";
import { Login } from "./Login";
import { Shell } from "./Shell";

/**
 * Gate decided by GET /session:
 *   200            -> the control room (tailnet mode never shows a login)
 *   401            -> token login (token deployments only)
 *   403            -> "device not allowed" screen (not on the tailnet)
 *   network/other  -> error with retry
 */
export function App() {
  const queryClient = useQueryClient();
  const session = useSession();
  const [adding, setAdding] = useState(false);
  const [forcedOut, setForcedOut] = useState(false);
  const [forbidden, setForbidden] = useState<ApiError | null>(null);

  useEffect(
    () =>
      onUnauthorized(() => {
        setForcedOut(true);
        queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== "session" });
      }),
    [queryClient],
  );
  useEffect(() => onForbidden((error) => setForbidden(error)), []);

  const onLoggedIn = useCallback(() => {
    setForcedOut(false);
    setAdding(false);
    void queryClient.invalidateQueries();
  }, [queryClient]);

  const retryForbidden = useCallback(() => {
    setForbidden(null);
    void queryClient.resetQueries();
  }, [queryClient]);

  const sessionError = session.error instanceof ApiError ? session.error : null;
  const deniedError = forbidden ?? (sessionError?.status === 403 ? sessionError : null);
  const unauthorized = forcedOut || sessionError?.isUnauthorized === true;

  if (deniedError) return <Forbidden error={deniedError} onRetry={retryForbidden} />;
  if (session.isPending && !forcedOut) {
    return (
      <main className="p-2">
        <Skeleton lines={4} />
      </main>
    );
  }
  if (unauthorized) return <Login onSuccess={onLoggedIn} />;
  if (session.error) {
    return (
      <main className="p-2">
        <ErrorState error={session.error} onRetry={() => void session.refetch()} />
      </main>
    );
  }
  if (adding) return <Login adding onSuccess={onLoggedIn} onCancel={() => setAdding(false)} />;

  return (
    <LiveProvider>
      <ActionsProvider>
      <Shell
        onAddProfile={() => setAdding(true)}
        onLoggedOut={() => {
          setForcedOut(true);
          queryClient.setQueryData(qk.session, undefined);
        }}
      />
      </ActionsProvider>
    </LiveProvider>
  );
}
