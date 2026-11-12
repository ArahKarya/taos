import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { ApiError, onUnauthorized } from "../api/client";
import { qk, useSession } from "../api/queries";
import { LiveProvider } from "../live/LiveProvider";
import { ErrorState, Skeleton } from "../ui/States";
import { Login } from "./Login";
import { Shell } from "./Shell";

/** Auth gate: /session decides between the login screen and the control room. */
export function App() {
  const queryClient = useQueryClient();
  const session = useSession();
  const [adding, setAdding] = useState(false);
  const [forcedOut, setForcedOut] = useState(false);

  useEffect(
    () =>
      onUnauthorized(() => {
        setForcedOut(true);
        queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== "session" });
      }),
    [queryClient],
  );

  const onLoggedIn = useCallback(() => {
    setForcedOut(false);
    setAdding(false);
    void queryClient.invalidateQueries();
  }, [queryClient]);

  const unauthorized = forcedOut || (session.error instanceof ApiError && session.error.isUnauthorized);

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
      <Shell
        onAddProfile={() => setAdding(true)}
        onLoggedOut={() => {
          setForcedOut(true);
          queryClient.setQueryData(qk.session, undefined);
        }}
      />
    </LiveProvider>
  );
}
