"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  CompanionApiError,
  actOnCompanion,
  askCompanion,
  deleteCompanion,
  fetchCompanion,
  saveCompanion,
  startCompanion,
  type ApplicationOption,
  type CompanionAction,
  type CompanionList,
  type CompanionReadiness,
  type CompanionQuestion,
} from "@/lib/companion";
import type { InitialRead } from "@/lib/interview-page-data";
import { createCompanionListening } from "@/lib/companion-listening";
import type { CreateCompanionSource } from "@/lib/companion-source";
import {
  companionReducer,
  initialCompanionState,
  latestQuestion,
  shownState,
  type ShownState,
} from "@/lib/companion-state";
import { DeleteButton } from "./delete-button";
import { ListeningPanel } from "./listening-panel";
import { QuestionForm } from "./question-form";
import { CompanionSessions } from "./session-list";
import { CompanionSetup } from "./setup";
import { SuggestionView } from "./suggestion-view";
import { useListening } from "./use-listening";

const PATH = "/interview/companion";
const GONE =
  "That session is gone. It was deleted, or the API restarted before it was saved. Nothing of it was kept.";

const SHOWN: Record<ShownState, { label: string; detail: string; variant: "default" | "go" | "attn" | "wait" }> = {
  not_started: { label: "Not started", detail: "Nothing is being heard or kept.", variant: "default" },
  listening_off: { label: "Listening off", detail: "Type or paste each question, or listen to the call's tab.", variant: "wait" },
  listening: { label: "Listening", detail: "Questions it hears go in the box. You press Suggest.", variant: "attn" },
  paused: { label: "Paused", detail: "Nothing is heard or suggested until you resume.", variant: "wait" },
  stopped: { label: "Stopped", detail: "", variant: "default" },
};

const messageOf = (error: unknown) =>
  error instanceof Error ? error.message : "Something went wrong. Try again.";
const isGone = (error: unknown) => error instanceof CompanionApiError && error.code === "not_found";

function StatusBar({ shown, saved, detail, children }: {
  shown: ShownState;
  saved: boolean;
  detail: string;
  children?: React.ReactNode;
}) {
  const { label, detail: usual, variant } = SHOWN[shown];
  const stopped = saved ? "Saved on this Mac." : "Not saved. Save it, or discard it.";
  return (
    <section aria-label="Session" className="desk-card flex flex-wrap items-center justify-between gap-3">
      <div role="status" className="flex flex-wrap items-center gap-3 text-sm">
        <Badge variant={variant}>{label}</Badge>
        <span className="text-ink-soft">{detail || (shown === "stopped" ? stopped : usual)}</span>
      </div>
      <div className="flex flex-wrap gap-2">{children}</div>
    </section>
  );
}

function Answered({ question, onCorrect }: { question: CompanionQuestion; onCorrect: (() => void) | null }) {
  return (
    <article className="desk-card space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h2 className="text-base font-medium text-ink">{question.text}</h2>
        {onCorrect ? <Button size="sm" onClick={onCorrect}>Correct question</Button> : null}
      </div>
      <SuggestionView suggestion={question.suggestion} />
    </article>
  );
}

function EarlierQuestions({ questions }: { questions: CompanionQuestion[] }) {
  if (questions.length === 0) return null;
  return (
    <section className="space-y-3" aria-label="Earlier questions">
      {[...questions].reverse().map((question) => (
        <details key={question.seq} className="desk-card">
          <summary className="cursor-pointer text-sm text-ink">{question.text}</summary>
          <div className="pt-4"><SuggestionView suggestion={question.suggestion} /></div>
        </details>
      ))}
    </section>
  );
}

/** `createSource` is the audio path (companion-source.ts). Typing never waits for it. */
export function CompanionWorkspace({ createSource = createCompanionListening, applications, sessions, initialReadiness }: {
  createSource?: CreateCompanionSource;
  applications?: InitialRead<ApplicationOption[]>;
  sessions?: InitialRead<CompanionList>;
  initialReadiness?: InitialRead<CompanionReadiness>;
}) {
  const router = useRouter();
  const params = useSearchParams();
  const urlSession = params.get("session")?.trim() ?? "";
  const [state, dispatch] = useReducer(companionReducer, undefined, initialCompanionState);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const request = useRef<AbortController | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  /** The session just closed. Its id stays in the URL until the router catches up. */
  const closed = useRef<string | null>(null);

  const { session } = state;
  const shown = shownState(state);
  const latest = latestQuestion(state);
  const listening = useListening(createSource, dispatch);
  const { stop: stopListening } = listening;
  /** Whether resuming the session should also resume listening. */
  const wasListening = useRef(false);

  const release = useCallback(() => {
    request.current?.abort();
    stopListening();
  }, [stopListening]);

  const leave = useCallback((message: string | null) => {
    closed.current = urlSession;
    release();
    dispatch({ type: "closed" });
    setNotice(message);
    router.replace(PATH, { scroll: false });
  }, [release, router, urlSession]);

  useEffect(() => release, [release]);

  // A refresh, or a session opened from the list: the id is in the URL, the text is not.
  useEffect(() => {
    if (!urlSession) closed.current = null;
    if (!urlSession || urlSession === session?.id || urlSession === closed.current) return;
    let current = true;
    fetchCompanion(urlSession)
      .then((found) => {
        if (current) dispatch({ type: "opened", session: found });
      })
      .catch((error: unknown) => {
        if (current) leave(isGone(error) ? GONE : messageOf(error));
      });
    return () => {
      current = false;
    };
  }, [urlSession, session?.id, leave]);

  const sessionState = session?.state;
  useEffect(() => {
    if (sessionState === "active") box.current?.focus();
  }, [sessionState]);

  /** One change at a time. A session that is gone closes the page's copy of it. */
  async function change(work: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setNotice(null);
    try {
      await work();
    } catch (error) {
      if (isGone(error) && session) leave(GONE);
      else setNotice(messageOf(error));
    } finally {
      setBusy(false);
    }
  }

  const start = (body: Parameters<typeof startCompanion>[0]) => change(async () => {
    const opened = await startCompanion(body);
    dispatch({ type: "opened", session: opened });
    router.replace(`${PATH}?session=${encodeURIComponent(opened.id)}`, { scroll: false });
  });

  /** The source stops hearing before the server is told, whatever the server answers. */
  const act = (id: string, action: CompanionAction) => change(async () => {
    if (action === "pause") {
      wasListening.current = state.source.state === "listening";
      if (state.source.state === "choosing") stopListening();
      else listening.pause();
    }
    if (action === "stop") release();
    dispatch({ type: "opened", session: await actOnCompanion(id, action) });
    if (action === "resume" && wasListening.current) listening.resume();
  });

  const save = (id: string) => change(async () => {
    dispatch({ type: "opened", session: await saveCompanion(id) });
  });

  const remove = (id: string) => change(async () => {
    release();
    await deleteCompanion(id);
    leave("Deleted. Nothing of that session is left.");
  });

  async function ask() {
    if (!session || !state.draft.text.trim()) return;
    request.current?.abort();
    const mine = new AbortController();
    request.current = mine;
    const seq = state.correcting ?? state.lastSeq + 1;
    dispatch({ type: "asked" });
    try {
      const question = await askCompanion(session.id, seq, state.draft, mine.signal);
      dispatch({ type: "answered", question });
    } catch (error) {
      if (mine.signal.aborted) return;
      if (isGone(error)) leave(GONE);
      else dispatch({ type: "failed", seq, message: messageOf(error) });
    }
  }

  // An automatic hint, once the heard question is in the box. Asking clears `due`.
  const askNow = useRef(ask);
  useEffect(() => {
    askNow.current = ask;
  });
  useEffect(() => {
    if (state.due) void askNow.current();
  }, [state.due]);

  if (!session) {
    return (
      <div className="space-y-6">
        <StatusBar shown={shown} saved={false} detail={urlSession ? "Opening your session…" : ""} />
        {notice ? <p role="alert" className="text-sm text-ink">{notice}</p> : null}
        {urlSession ? null : (
          <>
            <CompanionSetup applications={applications} initialReadiness={initialReadiness} initialApplicationId={params.get("application")?.trim() ?? ""} starting={busy}
              onStart={(body) => void start(body)} />
            <CompanionSessions initial={sessions} onOpen={(id) => router.replace(`${PATH}?session=${encodeURIComponent(id)}`, { scroll: false })} />
          </>
        )}
      </div>
    );
  }

  const active = session.state === "active";
  const title = [session.context.role, session.context.company].filter(Boolean).join(" at ");
  return (
    <div className="space-y-6">
      <StatusBar shown={shown} saved={session.saved}
        detail={shown === "listening" && state.autoHints ? "Questions it hears are put in the box and looked up at once." : ""}>
        {active ? <Button disabled={busy} onClick={() => void act(session.id, "pause")}>Pause</Button> : null}
        {session.state === "paused" ? <Button disabled={busy} onClick={() => void act(session.id, "resume")}>Resume</Button> : null}
        {session.state === "stopped" ? null : <Button disabled={busy} onClick={() => void act(session.id, "stop")}>Stop</Button>}
        {session.state === "stopped" && !session.saved ? (
          <Button variant="default" disabled={busy} onClick={() => void save(session.id)}>Save on this Mac</Button>
        ) : null}
        {session.saved ? <Button onClick={() => leave(null)}>Close</Button> : null}
        <DeleteButton label={session.state === "stopped" && !session.saved ? "Discard" : "Delete now"} disabled={busy}
          describes="this session's notes, questions and outlines" onDelete={() => void remove(session.id)} />
      </StatusBar>
      {notice ? <p role="alert" className="text-sm text-stop">{notice}</p> : null}
      {state.error ? <p role="alert" className="text-sm text-stop">{state.error}</p> : null}
      <p className="text-sm text-ink-soft">{[title, session.context.resume].filter(Boolean).join(". ")}</p>

      {active ? (
        <ListeningPanel sessionId={session.id} source={state.source} sound={listening.sound} autoHints={state.autoHints}
          onStart={() => listening.start(session.id)} onPause={listening.pause} onResume={listening.resume}
          onStop={stopListening} onUseWords={(text) => dispatch({ type: "useWords", text })}
          onAutoHints={(on) => dispatch({ type: "autoHints", on })} />
      ) : null}
      {active ? (
        <QuestionForm boxRef={box} text={state.draft.text} correcting={state.correcting !== null}
          waiting={state.pending !== null} heard={state.heard}
          onType={(text) => dispatch({ type: "typed", text })} onAsk={() => void ask()}
          onCancel={() => dispatch({ type: "cancelCorrection" })} onUseHeard={() => dispatch({ type: "useHeard" })} />
      ) : null}

      <p className="sr-only" role="status">
        {latest && state.pending === null ? `Outline ready for: ${latest.text}` : ""}
      </p>
      {latest ? (
        <Answered question={latest} onCorrect={active
          ? () => { dispatch({ type: "correct" }); box.current?.focus(); }
          : null} />
      ) : null}
      <EarlierQuestions questions={session.questions.slice(0, -1)} />
      {session.notes ? (
        <details className="desk-card">
          <summary className="cursor-pointer text-sm text-ink">Your notes</summary>
          <p className="whitespace-pre-wrap pt-3 text-sm text-ink-soft">{session.notes}</p>
        </details>
      ) : null}
    </div>
  );
}
