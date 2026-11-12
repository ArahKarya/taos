import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useActions } from "../../actions/ActionsProvider";
import { failText } from "../../actions/ActionDialog";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { pollTurn } from "../../actions/chatPoll";
import { ApiError } from "../../api/client";
import { apiU3 } from "../../api/endpointsU3";
import { useOverview } from "../../api/queries";
import { qkU3, useChatTurns } from "../../api/queriesU3";
import type { Mode } from "../../api/types";
import type { ChatTurn } from "../../api/typesU3";
import { useCurrentProfile } from "../../app/profile";
import { fmt } from "../../i18n";
import { cannotActText, u3 } from "../../i18n/u3";
import { fmtDuration } from "../../lib/backtest";
import { fmtNum } from "../../lib/decimal";
import { keepKeyAfter, newIdempotencyKey } from "../../lib/idempotency";
import { fmtClock } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { useNow } from "../../ui/useNow";

const t = u3.chat;
export const CHAT_MAX = 4000;

type Send =
  | { s: "idle" }
  | { s: "sending"; text: string; key: string }
  | { s: "waiting"; text: string; turnId: string; since: number }
  | { s: "failed"; text: string; key: string; error: ApiError; unknown: boolean };

function Msg({ who, at, text, role, live = false }: { who: string; at: string | null; text: string; role: "operator" | "agent" | "system"; live?: boolean }) {
  return (
    <li className="chat-msg" data-role={role}>
      <span className="chat-who">
        {at ? <span className="text-muted">{fmtClock(at)} </span> : null}
        {who}
        <span aria-hidden="true"> ›</span>
      </span>{" "}
      <span className="chat-text">{text}</span>
      {live ? <span className="cursor-block ml-1" aria-hidden="true" /> : null}
    </li>
  );
}

function Turn({ turn }: { turn: ChatTurn }) {
  return (
    <>
      <Msg role="operator" who={turn.login ?? t.you} at={turn.created_at} text={turn.prompt} />
      {turn.status === "done" ? <Msg role="agent" who={t.agent} at={turn.finished_at} text={turn.reply ?? ""} /> : null}
      {turn.status === "failed" ? <Msg role="system" who={t.agent} at={turn.finished_at} text={turn.reply ?? t.failed} /> : null}
      {turn.status === "pending" ? <Msg role="agent" who={t.agent} at={null} text="…" live /> : null}
    </>
  );
}

/**
 * Operator chat with the agent: web chat = operator chat (said up front). The message is an
 * action (`chat`, idempotent); the whole reply arrives by long-polling `chat/turns/{id}` (the
 * agent loop does not stream tokens). Enter sends, Shift+Enter is a newline; works at 375 px.
 */
export function ChatPane({ profile, mode }: { profile: string; mode: Mode | null }) {
  const queryClient = useQueryClient();
  const actions = useActions();
  const actor = useActor(profile);
  const { pollS } = useCurrentProfile();
  const llm = useOverview(profile, pollS).data?.data.llm;
  const hasIdentity = !actor.loading && actor.identity !== null;
  const history = useChatTurns(profile, hasIdentity);
  const now = useNow(1000);
  const [draft, setDraft] = useState("");
  const [send, setSend] = useState<Send>({ s: "idle" });
  const abort = useRef<AbortController | null>(null);
  const logRef = useRef<HTMLOListElement>(null);
  const stick = useRef(true);
  const inputId = useId();

  const turns = useMemo(() => [...(history.data?.pages.flatMap((p) => p.items) ?? [])].reverse(), [history.data]);
  const busy = send.s === "sending" || send.s === "waiting";
  const blocked = !actor.loading && !actor.chat.available ? cannotActText(actor.canAct ? (actor.chat.reason ?? "chat_unavailable") : actor.reasonCode) : null;
  const tooLong = draft.length > CHAT_MAX;
  const inHistory = send.s === "waiting" && turns.some((x) => x.id === send.turnId && x.status !== "pending");

  useEffect(() => () => abort.current?.abort(), []);
  useLayoutEffect(() => {
    const el = logRef.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [turns.length, send]);

  const wait = async (text: string, turnId: string) => {
    const ctrl = new AbortController();
    abort.current = ctrl;
    setSend({ s: "waiting", text, turnId, since: Date.now() });
    try {
      await pollTurn(async (id) => (await apiU3.chatTurn(profile, id, 25)).data, turnId, ctrl.signal);
    } catch {
      // Polling gave up: the turn still finishes in the daemon; the history refresh shows it.
    }
    await queryClient.invalidateQueries({ queryKey: qkU3.chat(profile) });
    if (!ctrl.signal.aborted) setSend({ s: "idle" });
  };

  const run = async (text: string, key: string) => {
    stick.current = true;
    setSend({ s: "sending", text, key });
    try {
      const { data } = await apiU3.chat(profile, text, { idempotencyKey: key });
      const turnId = typeof data.result.turn_id === "string" ? data.result.turn_id : null;
      if (turnId) await wait(text, turnId);
      else setSend({ s: "idle" });
    } catch (e) {
      const error = e instanceof ApiError ? e : new ApiError(0, "network", "network");
      const unknown = keepKeyAfter(error.status, error.code);
      if (!unknown) setDraft(text); // Definitely not sent: give the text back for editing.
      setSend({ s: "failed", text, key, error, unknown });
    }
  };

  const submit = () => {
    const text = draft.trim();
    if (!text || busy || blocked || tooLong) return;
    setDraft("");
    void run(text, newIdempotencyKey());
  };

  const stop = () => {
    abort.current?.abort();
    void queryClient.invalidateQueries({ queryKey: qkU3.chat(profile) });
    setSend({ s: "idle" });
  };

  const newChat = () =>
    actions.open({
      kind: "chat-new",
      profile,
      mode,
      title: t.titleNew,
      effect: t.effectNew,
      facts: [{ label: u3.dialog.profile, value: profile }],
      confirmLabel: t.newChat,
      run: (a) => apiU3.chatNew(profile, a),
      invalidate: [qkU3.chat(profile)],
    });

  const budget = llm && llm.budget_today_usd ? fmt(t.budget, { spent: fmtNum(llm.spent_today_usd ?? "0"), budget: fmtNum(llm.budget_today_usd) }) : null;

  return (
    <Pane title={t.pane} id="chat" aside={budget ? <span>{budget}</span> : null}>
      <p className="m-0 mb-[0.25lh]" role="note">
        <span className="tag tag-warn">[WARN]</span> {t.notice}
      </p>
      {history.isPending && hasIdentity ? <Skeleton lines={4} width={60} /> : null}
      {history.error && !history.data ? <ErrorState error={history.error} onRetry={() => void history.refetch()} /> : null}
      {history.hasNextPage ? (
        <button type="button" className="btn btn-sm mb-[0.25lh]" disabled={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()}>
          {t.older}
        </button>
      ) : null}
      <ol
        ref={logRef}
        className="chat-log m-0 list-none p-0"
        role="log"
        aria-label={t.pane}
        aria-live="polite"
        tabIndex={0}
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
        }}
      >
        {history.data && turns.length === 0 && send.s === "idle" ? (
          <li>
            <Empty>{t.empty}</Empty>
          </li>
        ) : null}
        {turns.map((x) => (send.s === "waiting" && x.id === send.turnId && !inHistory ? null : <Turn key={x.id} turn={x} />))}
        {send.s === "sending" || (send.s === "waiting" && !inHistory) ? (
          <>
            <Msg role="operator" who={actor.identity?.login ?? t.you} at={null} text={send.text} />
            <Msg role="agent" who={t.agent} at={null} text={send.s === "waiting" ? fmt(t.thinking, { t: fmtDuration((now - send.since) / 1000) }) : "…"} live />
          </>
        ) : null}
      </ol>
      {send.s === "failed" ? (
        <div className="mt-[0.25lh]" aria-live="polite">
          <p className="m-0" data-testid="chat-outcome">
            <span className="tag tag-fail">[FAIL]</span> {failText(send.error)}
          </p>
          <div className="flex flex-wrap items-center gap-1">
            {send.unknown ? (
              <>
                <span className="text-warn">{u3.dialog.retryNote}</span>
                <button type="button" className="btn btn-sm" onClick={() => void run(send.text, send.key)}>
                  {u3.dialog.retry}
                </button>
              </>
            ) : null}
            <button type="button" className="btn btn-sm" onClick={() => setSend({ s: "idle" })}>
              {u3.dialog.close}
            </button>
          </div>
        </div>
      ) : null}
      <form
        className="chat-compose mt-[0.25lh]"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <span className="font-bold text-pri" aria-hidden="true">
          &gt;
        </span>
        <label htmlFor={inputId} className="sr-only">
          {t.placeholder}
        </label>
        <textarea
          id={inputId}
          className="chat-input"
          rows={1}
          value={draft}
          placeholder={blocked ?? t.placeholder}
          disabled={blocked !== null}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          aria-describedby={`${inputId}-keys`}
        />
        {busy ? (
          <button type="button" className="btn btn-sm" onClick={stop}>
            {t.stop}
          </button>
        ) : (
          <button type="submit" className="btn btn-sm btn-pri" disabled={!draft.trim() || blocked !== null || tooLong}>
            {t.send}
          </button>
        )}
      </form>
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-[0.25lh]">
        <span id={`${inputId}-keys`} className={tooLong ? "text-warn" : "text-muted max-md:hidden"}>
          {tooLong ? fmt(t.tooLong, { max: CHAT_MAX }) : t.keys}
        </span>
        <button type="button" className="btn btn-sm" disabled={blocked !== null || busy} onClick={newChat}>
          {t.newChat}…
        </button>
      </div>
      <Identity actor={actor} />
    </Pane>
  );
}
