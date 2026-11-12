import { useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import { api } from "../api/endpoints";
import { fmt, s } from "../i18n";

export function loginErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) return s.errors.network;
  switch (error.status) {
    case 0:
      return s.errors.network;
    case 400:
      return s.login.empty;
    case 401:
      return s.login.wrong;
    case 403:
      return s.login.forbidden;
    case 413:
      return s.login.tooLarge;
    case 409:
      return s.login.notUsed;
    case 429:
      return fmt(s.login.locked, { min: Math.max(1, Math.ceil((error.retryAfterS ?? 300) / 60)) });
    default:
      return fmt(s.errors.generic, { code: `${error.status} ${error.code}` });
  }
}

interface LoginProps {
  onSuccess: (profiles: string[]) => void;
  /** Adding a profile to an existing session rather than the first login. */
  adding?: boolean;
  onCancel?: () => void;
}

/** Token login. The token lives only in this component's state until it is posted. */
export function Login({ onSuccess, adding = false, onCancel }: LoginProps) {
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const value = token.trim();
    if (!value) {
      setError(s.login.empty);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.login(value);
      setToken("");
      onSuccess(data.profiles);
    } catch (err) {
      setError(loginErrorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main id="main" className="flex min-h-dvh items-start justify-center px-1 pt-[12vh]">
      <form onSubmit={submit} className="pane w-full max-w-[64ch]" aria-labelledby="login-title" noValidate>
        <div className="pane-title">
          <h1 id="login-title" className="title-text m-0 text-[1em]">
            TAOS · {adding ? s.login.addTitle : s.login.title}
          </h1>
        </div>
        <p className="m-0 mb-[0.5lh] text-muted">{s.login.help}</p>
        <label htmlFor="token" className="block text-fg">
          {s.login.prompt}
        </label>
        <div className="flex items-center gap-1 border border-line-strong px-1 focus-within:border-pri">
          <span className="font-bold text-pri" aria-hidden="true">
            &gt;
          </span>
          <input
            id="token"
            name="token"
            type="password"
            autoComplete="off"
            autoCapitalize="off"
            spellCheck={false}
            autoFocus
            className="min-h-[2lh] min-w-0 flex-1 border-0 bg-transparent p-0 font-[inherit] text-bright outline-none focus-visible:outline-none"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? "login-error" : "login-note"}
          />
          {!token ? <span className="cursor-block" aria-hidden="true" /> : null}
        </div>
        <div className="min-h-[1.5lh] pt-[0.25lh]" aria-live="assertive">
          {error ? (
            <p id="login-error" role="alert" className="m-0 text-loss">
              <span className="tag tag-fail">[FAIL]</span> {error}
            </p>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button type="submit" className="btn btn-pri" disabled={busy}>
            {busy ? `${s.login.submitting}…` : s.login.submit}
          </button>
          {onCancel ? (
            <button type="button" className="btn" onClick={onCancel}>
              {s.login.cancel}
            </button>
          ) : null}
        </div>
        <p id="login-note" className="m-0 mt-[0.75lh] text-muted">
          {s.login.note}
        </p>
      </form>
    </main>
  );
}
