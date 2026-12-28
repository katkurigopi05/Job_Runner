"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { AnyJobRequestError, type ReplyAsk, type SessionView } from "@/lib/anyjob-api";
import { examApi, faultLabel, saveExam, type ExamFault, type SealedExam } from "@/lib/anyjob-exam";
import { finish, report, retry } from "@/lib/anyjob-report";
import { AnyJobTalk, type TalkPorts } from "@/lib/anyjob-talk";
import { hasVoiceFor, openSound } from "@/lib/anyjob-voice";
import { ExamClock, ExamResult, ExamRules, ExamTalk } from "./exam-panels";

export function ExamRun({ id, initial, ports, changing, onLeave, onRetry, onRepeat }: {
  id: string;
  initial?: SessionView;
  ports: TalkPorts;
  changing: boolean;
  onLeave: () => void;
  onRetry?: () => void;
  onRepeat: (id: string) => void;
}) {
  const [reading, setReading] = useState(() => initial ? { session: initial, at: performance.now() } : null);
  const [talk, setTalk] = useState<AnyJobTalk | null>(null);
  const [result, setResult] = useState<SealedExam | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [missing, setMissing] = useState(false);
  const [fault, setFault] = useState<ExamFault | null>(null);
  const [ending, setEnding] = useState(false);
  const [readAgain, setReadAgain] = useState(0);
  const lifetime = useRef<AbortController | null>(null);
  const active = useRef<AnyJobTalk | null>(null);
  const operation = useRef(0);
  const locked = useRef(false);
  const missedAsk = useRef<ReplyAsk | undefined>(undefined);
  const exam = reading?.session.exam;
  const state = exam?.state;

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    function leave() {
      controller.abort();
      active.current?.detach();
    }
    function returnToPage(event: PageTransitionEvent) {
      if (event.persisted) window.location.reload();
    }
    window.addEventListener("pagehide", leave);
    window.addEventListener("pageshow", returnToPage);
    return () => {
      window.removeEventListener("pagehide", leave);
      window.removeEventListener("pageshow", returnToPage);
      leave();
    };
  }, []);

  useEffect(() => {
    if (busy || error || result || (state && !["preparing", "running", "grading", "sealed"].includes(state))) return;
    const controller = new AbortController();
    let timer: number;
    async function read() {
      const guard = operation.current;
      const { signal } = controller;
      const current = () => !signal.aborted && guard === operation.current;
      try {
        let session: SessionView = exam?.sealed_id && reading ? reading.session : await examApi.read(id, signal);
        if (!current()) return;
        if (session.exam?.state === "running" && !active.current) {
          session = await examApi.pause(id, "page", signal);
          if (!current()) return;
          setFault("page");
        }
        setReading({ session, at: performance.now() });
        if (session.exam?.sealed_id) {
          const sealed = await examApi.result(session.exam.sealed_id, signal);
          if (current()) setResult(sealed);
          return;
        }
        if (session.exam?.state === "failed" && session.is_finished) {
          const status = await report(id, signal);
          if (current() && status.state === "failed") setError(status.detail);
        }
        if (!session.exam) {
          setMissing(true);
          setError("This exam is no longer open.");
        }
        if (current() && ["preparing", "running", "grading"].includes(session.exam?.state ?? "")) {
          timer = window.setTimeout(() => void read(), 2000);
        }
      } catch (failure) {
        if (!current()) return;
        if (!exam?.sealed_id && failure instanceof AnyJobRequestError && failure.status === 404) {
          setMissing(true);
          setError("This exam is no longer open.");
        } else {
          setError(messageOf(failure));
        }
      }
    }
    timer = window.setTimeout(() => void read(), !state || state === "sealed" ? 0 : 2000);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
    // The polling loop owns the current reading until an action or state change replaces it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, state, busy, error, result, readAgain]);

  function stopTalk() {
    active.current?.detach();
    active.current = null;
    setTalk(null);
  }

  async function run(action: (signal: AbortSignal) => Promise<void>) {
    const signal = lifetime.current?.signal;
    if (!signal || signal.aborted || locked.current) return;
    locked.current = true;
    operation.current += 1;
    setBusy(true);
    setError("");
    try {
      await action(signal);
    } catch (failure) {
      if (!signal.aborted) setError(messageOf(failure));
    } finally {
      locked.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  function attach(session: SessionView) {
    const next = new AnyJobTalk(session, {
      ...ports,
      hasVoice: hasVoiceFor,
      onExamFault(kind, ask) {
        if (active.current !== next) return;
        missedAsk.current = ask;
        setFault(kind);
        stopTalk();
        // Speech can fail while Start or Continue is still completing.
        queueMicrotask(() => void pause(kind));
      },
    });
    next.subscribe(() => {
      if (active.current === next && next.getView().status === "finished") {
        queueMicrotask(() => { if (active.current === next) void end(); });
      }
    });
    active.current = next;
    setTalk(next);
    return next;
  }

  function pause(kind: ExamFault) {
    return run(async (signal) => {
      const session = await examApi.pause(id, kind, signal);
      if (!signal.aborted) setReading({ session, at: performance.now() });
    });
  }

  function start() {
    void run(async (signal) => {
      unlockSound();
      const session = await examApi.start(id, signal);
      if (signal.aborted) return;
      setReading({ session, at: performance.now() });
      attach(session).open();
    });
  }

  function resume() {
    void run(async (signal) => {
      unlockSound();
      // Read the pending reply while paused, before the clock starts again.
      const session = await examApi.read(id, signal);
      const resumed = await examApi.resume(id, signal);
      if (signal.aborted) return;
      setReading({ session: resumed, at: performance.now() });
      setFault(null);
      attach(resumed).resume({ ...session, ...resumed }, missedAsk.current);
      missedAsk.current = undefined;
    });
  }

  function end() {
    return run(async (signal) => {
      setEnding(true);
      stopTalk();
      try {
        await finish(id, signal);
        const session = await examApi.read(id, signal);
        if (!signal.aborted) setReading({ session, at: performance.now() });
      } finally {
        if (!signal.aborted) setEnding(false);
      }
    });
  }

  function retryMarking() {
    void run(async (signal) => {
      await retry(id, signal);
      const session = await examApi.read(id, signal);
      if (!signal.aborted) setReading({ session, at: performance.now() });
    });
  }

  function leave() {
    saveExam(null);
    onLeave();
  }

  if (result) return (
    <div className="space-y-3">
      <ExamResult result={result} repeatDisabled={changing} onRepeat={onRepeat} />
      <Button variant="outline" onClick={leave}>Back to the job form</Button>
    </div>
  );

  if (state === "ready" && exam?.brief) return (
    <div className="space-y-3">
      {error ? <p role="status">{error}</p> : null}
      <ExamRules brief={exam.brief} busy={busy} onStart={start} />
      {error ? <Button variant="outline" onClick={retryRead}>Check exam status</Button> : null}
    </div>
  );

  function retryRead() {
    // Drop the stale snapshot so a failed action can be reconciled with the server.
    setReading(null);
    setError("");
    setReadAgain((value) => value + 1);
  }

  const isMarkedFailed = state === "failed" && reading?.session.is_finished;
  const stoppedBy = fault ?? exam?.disruptions.at(-1)?.kind;
  return (
    <section className="desk-card space-y-4" aria-label="Exam">
      {ending || state === "grading" || state === "sealed" ? <p role="status">Marking and storing your result.</p> : null}
      {state === "preparing" ? <p role="status">Preparing your exam. This can take two minutes.</p> : null}
      {!state && !error ? <p role="status">Checking the exam…</p> : null}
      {error ? <p role="status">{error}</p> : null}
      {state === "failed" && !isMarkedFailed ? (
        <>
          <p role="status">{reading?.session.detail}</p>
          <Button disabled={busy || changing} onClick={onRetry ?? leave}>{onRetry ? "Try again" : "Back to the job form"}</Button>
        </>
      ) : null}
      {isMarkedFailed ? (
        <>
          {!error ? <p role="status">The exam result could not be stored.</p> : null}
          <Button disabled={busy} onClick={retryMarking}>Try marking again</Button>
        </>
      ) : null}
      {error && (missing || state === "sealed") ? <Button variant="outline" onClick={leave}>Back to the job form</Button> : null}
      {error && !missing && !isMarkedFailed && !fault && (state !== "running" || talk) ? (
        <Button disabled={busy} onClick={retryRead}>Check exam status</Button>
      ) : null}
      {(state === "paused" || state === "running") && exam && reading && !ending ? (
        <>
          <ExamClock seconds={exam.seconds_left} readAt={reading.at} running={state === "running" && !busy && !fault && !!talk}
            onTime={() => void end()} />
          {state === "paused" ? (
            <>
              <p role="status">The clock is stopped{stoppedBy ? `: ${faultLabel[stoppedBy]}` : ""}. This does not count against you.</p>
              <Button disabled={busy} onClick={resume}>Continue</Button>
            </>
          ) : fault ? (
            error ? <Button disabled={busy} onClick={() => void pause(fault)}>Try stopping the clock again</Button>
              : <p role="status">Stopping the clock…</p>
          ) : talk ? <ExamTalk talk={talk} /> : null}
          <Button variant="outline" disabled={busy || (state === "running" && !!fault)}
            onClick={() => { if (window.confirm("End the exam and mark your answers?")) void end(); }}>
            End the exam
          </Button>
        </>
      ) : null}
    </section>
  );
}

function messageOf(error: unknown) {
  return error instanceof Error ? error.message : "Something went wrong. Try again.";
}

function unlockSound() {
  try { openSound(); }
  catch {
    // The voice reports a fault if playback still fails after the exam starts.
  }
}
