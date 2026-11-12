import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { CHAT_MAX, sendChat } from "../../api/chat";
import { ApiError } from "../../api/client";
import { apiU3 } from "../../api/endpointsU3";
import { qkU3, useChatState } from "../../api/queriesU3";
import type { ChatMessage } from "../../api/typesU3";
import { fmt } from "../../i18n";
import { cannotActText, errorText, u3 } from "../../i18n/u3";
import { fmtNum } from "../../lib/decimal";
import { keepKeyAfter, newIdempotencyKey } from "../../lib/idempotency";
import { fmtClock } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";

const t = u3.chat;

type Send =
  | { s: "idle" }
  | { s: "sending" | "streaming"; text: string; key: string; reply: string }
  | { s: "failed"; text: string; key: string; reply: string; code: string; unknown: boolean };

function Line({ m, streaming = false }: { m: Pick<ChatMessage, "role" | "text" | "at" | "author" | "channel">; streaming?: boolean }) {
  const who = m.role === "operator" ? (m.author ?? t.roles.operator) : (t.roles[m.role] ?? m.role);
  return (
    <li className="chat-msg" data-role={m.role}>
      <span className="chat-who">
        <span className="text-muted">{fmtClock(m.at)}</span> {who}
        {m.channel && m.channel !== "web" && m.channel !== m.author ? <span className="text-muted"> ({m.channel})</span> : null}
        <span aria-hidden="true"> ›</span>
      </span>{" "}
      <span className="chat-text">{m.text}</span>
      {streaming ? <span className="cursor-block ml-1" aria-hidden="true" /> : null}
    </li>
  );
}

function useHistory(profile: string) {
  return useInfiniteQuery({
    queryKey: qkU3.chat(profile),
    queryFn: ({ pageParam }) => apiU3.chatHistory(profile, { cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    refetchInterval: 15_000,
  });
}

/**
 * Operator chat with the agent. Web chat has the same powers as Telegram (said up front); the
 * reply streams in; Enter sends, Shift+Enter is a newline; works down to a 375 px phone.
 */
export function ChatPane({ profile }: { profile: string }) {
  const queryClient = useQueryClient();
  const actor = useActor();
  const history = useHistory(profile);
  const state = useChatState(profile).data?.data;
  const [draft, setDraft] = useState("");
  const [send, setSend] = useState<Send>({ s: "idle" });
  const abort = useRef<AbortController | null>(null);
  const logRef = useRef<HTMLOListElement>(null);
  const stick = useRef(true);
  const inputId = useId();

  const messages = useMemo(() => [...(history.data?.pages.flatMap((p) => p.items) ?? [])].reverse(), [history.data]);
  const busy = send.s === "sending" || send.s === "streaming";
  const blocked = !actor.canAct ? cannotActText(actor.reasonCode) : state?.budget.exhausted ? t.budgetOut : state && !state.daemon_running ? t.daemonDown : null;
  const tooLong = draft.length > CHAT_MAX;

  useEffect(() => () => abort.current?.abort(), []);
  useLayoutEffect(() => {
    const el = logRef.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [messages.length, send]);

  const run = async (text: string, key: string) => {
    const ctrl = new AbortController();
    abort.current = ctrl;
    stick.current = true;
    setSend({ s: "sending", text, key, reply: "" });
    try {
      await sendChat(
        profile,
        text,
        key,
        (ev) => {
          if (ev.event === "delta") setSend((cur) => (cur.s === "idle" ? cur : { ...cur, s: "streaming", reply: cur.reply + ev.data.text }));
          if (ev.event === "error") setSend((cur) => (cur.s === "idle" ? cur : { ...cur, s: "failed", code: ev.data.code, unknown: false }));
        },
        ctrl.signal,
      );
      await queryClient.invalidateQueries({ queryKey: qkU3.chat(profile) });
      setSend((cur) => (cur.s === "failed" ? cur : { s: "idle" }));
    } catch (e) {
      const err = e instanceof ApiError ? e : new ApiError(0, "network", "network");
      const unknown = keepKeyAfter(err.status, err.code);
      if (!unknown) setDraft(text); // Refused: nothing was sent, give the text back for editing.
      setSend((cur) => (cur.s === "idle" ? cur : { ...cur, s: "failed", code: err.code, unknown }));
    } finally {
      void queryClient.invalidateQueries({ queryKey: qkU3.chatState(profile) });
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

  const budget = state ? fmt(t.budgetLeft, { spent: fmtNum(state.budget.spent_today_usd), budget: fmtNum(state.budget.budget_today_usd) }) : null;

  return (
    <Pane title={t.pane} id="chat" aside={budget ? <span>{budget}</span> : null}>
      <p className="m-0 mb-[0.25lh]" role="note">
        <span className="tag tag-warn">[WARN]</span> {t.notice}
      </p>
      {state?.busy ? <p className="m-0 text-info">{t.busy}</p> : null}
      {history.isPending ? <Skeleton lines={4} width={60} /> : null}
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
        {history.data && messages.length === 0 && send.s === "idle" ? (
          <li>
            <Empty>{t.empty}</Empty>
          </li>
        ) : null}
        {messages.map((m) => (
          <Line key={m.id} m={m} />
        ))}
        {send.s !== "idle" ? (
          <>
            <Line m={{ role: "operator", text: send.text, at: new Date().toISOString(), author: actor.identity?.login ?? null, channel: "web" }} />
            {send.reply || busy ? <Line m={{ role: "agent", text: send.reply || (send.s === "sending" ? `${t.sending}…` : ""), at: new Date().toISOString(), author: null, channel: "web" }} streaming={busy} /> : null}
          </>
        ) : null}
      </ol>
      {send.s === "failed" ? (
        <div className="mt-[0.25lh]" aria-live="polite">
          <p className="m-0" data-testid="chat-outcome">
            <span className="tag tag-fail">[FAIL]</span> {errorText(send.code)}
          </p>
          {send.unknown ? (
            <div className="flex flex-wrap items-center gap-1">
              <span className="text-warn">{u3.dialog.retryNote}</span>
              <button type="button" className="btn btn-sm" onClick={() => void run(send.text, send.key)}>
                {u3.dialog.retry}
              </button>
              <button type="button" className="btn btn-sm" onClick={() => setSend({ s: "idle" })}>
                {u3.dialog.close}
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
      <form
        className="chat-compose mt-[0.25lh]"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <span className="pb-[0.2lh] font-bold text-pri" aria-hidden="true">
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
      <div className="flex flex-wrap justify-between gap-x-2">
        <span id={`${inputId}-keys`} className={tooLong ? "text-warn" : "text-muted max-md:hidden"}>
          {tooLong ? fmt(t.tooLong, { max: CHAT_MAX }) : t.keys}
        </span>
        <Identity actor={actor} />
      </div>
    </Pane>
  );
}
