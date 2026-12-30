"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { AnyJobRequestError, anyJobApi, getExample, isLesson, type ExamplePracticeData, type JobChoice, type SessionView } from "@/lib/anyjob-api";
import { saveExam, savedExam, type ExamChoice } from "@/lib/anyjob-exam";
import { memoryApi, type DailyChoice } from "@/lib/anyjob-memory";
import { finish, report, retry, watchReport, type ReportView, type RequestReport } from "@/lib/anyjob-report";
import { AnyJobTalk } from "@/lib/anyjob-talk";
import { createVoice, openSound } from "@/lib/anyjob-voice";
import { loadVoiceChoice } from "@/lib/anyjob-voice-choice";
import { LiveAudioController } from "@/lib/interview-live-audio";
import { createUuid } from "@/lib/interview-live";
import { getLocalVoices } from "@/lib/interview-live-tts";
import { DailyPanel } from "./daily-panel";
import { ExamHistory } from "./exam-history";
import { ExamRun } from "./exam-run";
import { ExamplePractice } from "./example-practice";
import { JobForm } from "./job-form";
import { LessonSummary } from "./lesson-summary";
import { Results } from "./results";
import { TalkPanel } from "./talk-panel";

const messageOf = (error: unknown) =>
  error instanceof Error ? error.message : "Something went wrong. Try again.";

const SAVED_PRACTICE = "any-job-practice";
const PRACTICE_GONE = "That practice is no longer open.";

type ActiveExam = { id: string; session?: SessionView; job?: ExamChoice };

type PracticeChoice = JobChoice | DailyChoice;

type SavedPractice = { id: string; job: PracticeChoice; isFinishing: boolean };

const kindOf = ({ mode }: PracticeChoice) =>
  mode === "daily" ? "daily practice" : mode === "learn" ? "lesson" : "practice interview";

function savedPractice(): SavedPractice | null {
  try {
    const value = window.sessionStorage.getItem(SAVED_PRACTICE);
    return value ? JSON.parse(value) as SavedPractice : null;
  } catch {
    return null;
  }
}

function savePractice(practice: SavedPractice | null, endedId?: string): void {
  try {
    if (practice) window.sessionStorage.setItem(SAVED_PRACTICE, JSON.stringify(practice));
    else if (savedPractice()?.id === endedId) window.sessionStorage.removeItem(SAVED_PRACTICE);
  } catch {
    // The current practice still works when the browser blocks storage.
  }
}

function isMissing(error: unknown): boolean {
  return error instanceof AnyJobRequestError && error.status === 404;
}

const PORTS = {
  api: anyJobApi,
  createVoice,
  createAudio: () => new LiveAudioController(),
  newId: createUuid,
  now: () => performance.now(),
};

const subscribeNothing = () => () => undefined;

/** A sample must not talk over the interviewer, or into an open microphone. */
function useCanListen(talk: AnyJobTalk | null): boolean {
  const read = () => {
    const view = talk?.getView();
    return !view || (view.status !== "speaking" && !view.isMicOn);
  };
  return useSyncExternalStore(talk?.subscribe ?? subscribeNothing, read, read);
}

export function AnyJobPractice() {
  const [exam, setExam] = useState<ActiveExam | null>(null);
  const [practice, setPractice] = useState<{ talk: AnyJobTalk; job: PracticeChoice } | null>(null);
  const talk = practice?.talk ?? null;
  const [results, setResults] = useState<ReportView | null>(null);
  const judging = useRef<AbortController | null>(null);
  const nextRequest = useRef<RequestReport>(finish);
  const [isStarting, setIsStarting] = useState(false);
  const [isChecking, setIsChecking] = useState(true);
  const [saved, setSaved] = useState<SavedPractice | null>(null);
  const page = useRef<AbortController | null>(null);
  const [isChanging, setIsChanging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [example, setExample] = useState<ExamplePracticeData | null>(null);
  const [isExampleShown, setIsExampleShown] = useState(false);
  const canListen = useCanListen(talk);
  const current = useRef<AnyJobTalk | null>(null);
  /** Rises with every choice, so a session that opens late for an older one is ended. */
  const choice = useRef(0);

  useEffect(() => {
    const request = new AbortController();
    void getExample(request.signal).then((found) => {
      if (!request.signal.aborted && found?.turns.length) setExample(found);
    }).catch(() => {
      // The example is optional.
    });
    return () => request.abort();
  }, []);

  useEffect(() => {
    const lifetime = new AbortController();
    page.current = lifetime;
    // Chrome loads its voices only after they are first asked for.
    getLocalVoices();
    void loadVoiceChoice();

    async function checkPractice() {
      const storedExam = savedExam();
      if (storedExam && !lifetime.signal.aborted) {
        setExam(storedExam);
        setIsChecking(false);
        return;
      }
      const stored = savedPractice();
      try {
        if (stored) await anyJobApi.read(stored.id, lifetime.signal);
        if (!lifetime.signal.aborted) setSaved(stored);
      } catch (failure) {
        if (lifetime.signal.aborted || !stored) return;
        if (isMissing(failure)) {
          savePractice(null, stored.id);
          setError(PRACTICE_GONE);
        } else {
          setSaved(stored);
          setError(messageOf(failure));
        }
      } finally {
        if (!lifetime.signal.aborted) setIsChecking(false);
      }
    }

    function leave() {
      lifetime.abort();
      judging.current?.abort();
      current.current?.detach();
      current.current = null;
    }

    function returnToPage(event: PageTransitionEvent) {
      if (event.persisted) window.location.reload();
    }

    queueMicrotask(() => {
      if (!lifetime.signal.aborted) void checkPractice();
    });
    window.addEventListener("pagehide", leave);
    window.addEventListener("pageshow", returnToPage);
    return () => {
      window.removeEventListener("pagehide", leave);
      window.removeEventListener("pageshow", returnToPage);
      leave();
    };
  }, []);

  async function resolveSaved(shouldContinue: boolean) {
    const lifetime = page.current;
    if (!saved || !lifetime || lifetime.signal.aborted || isStarting) return;
    setIsStarting(true);
    setError(null);
    try {
      if (!shouldContinue) {
        await anyJobApi.end(saved.id);
        savePractice(null, saved.id);
      } else {
        // Read again because a reply or report may finish while the choice is shown.
        const session = await anyJobApi.read(saved.id, lifetime.signal);
        if (lifetime.signal.aborted) return;
        const active = new AnyJobTalk(session, PORTS);
        current.current = active;
        setPractice({ talk: active, job: saved.job });
        active.resume(saved.isFinishing ? { ...session, is_finished: true } : session);
        if (session.is_finished || saved.isFinishing) {
          void readResults(active, saved.job, session.is_finished ? report : finish);
        }
      }
      if (!lifetime.signal.aborted) setSaved(null);
    } catch (failure) {
      if (lifetime.signal.aborted) return;
      if (isMissing(failure)) {
        savePractice(null, saved.id);
        setSaved(null);
        setError(PRACTICE_GONE);
      } else {
        setError(messageOf(failure));
      }
    } finally {
      if (!lifetime.signal.aborted) setIsStarting(false);
    }
  }

  async function start(job: ExamChoice | DailyChoice) {
    // Made while the press still counts, or the browser may keep it silent.
    if (job.mode !== "exam") openSound();
    void loadVoiceChoice();
    const lifetime = page.current;
    if (!lifetime || lifetime.signal.aborted) return;
    choice.current += 1;
    const mine = choice.current;
    const old = current.current;
    current.current = null;
    judging.current?.abort();
    judging.current = null;
    nextRequest.current = finish;
    setResults(null);
    setPractice(null);
    setIsExampleShown(false);
    setIsStarting(true);
    setError(null);
    try {
      if (old) {
        await old.close();
        savePractice(null, old.getView().session.id);
      }
    } catch (failure) {
      if (mine === choice.current) setError(`The last practice was not ended on the server: ${messageOf(failure)}`);
    }
    if (mine !== choice.current || lifetime.signal.aborted) return;
    try {
      const session = await (job.mode === "daily" ? memoryApi.start(job.job_key) : anyJobApi.start(job));
      if (lifetime.signal.aborted) return;
      if (mine !== choice.current) {
        await anyJobApi.end(session.id);
        return;
      }
      if (job.mode === "exam") {
        saveExam(session.id, job);
        setExam({ id: session.id, session, job });
        return;
      }
      savePractice({ id: session.id, job, isFinishing: false });
      const next = new AnyJobTalk(session, PORTS);
      current.current = next;
      setPractice({ talk: next, job });
      setIsChanging(false);
      next.open();
    } catch (failure) {
      if (mine === choice.current) setError(messageOf(failure));
    } finally {
      if (mine === choice.current) setIsStarting(false);
    }
  }

  async function readResults(
    active = practice?.talk, job = practice?.job, request = nextRequest.current,
  ) {
    if (!active || !job || active !== current.current || judging.current) return;
    const id = active.getView().session.id;
    savePractice({ id, job, isFinishing: true });
    active.finish();
    setIsChanging(false);
    setResults({ state: "judging", message: isLesson(job.mode) ? "Summing up the lesson." : "Reading your answers." });
    const controller = new AbortController();
    judging.current = controller;
    try {
      const view = await watchReport(id, request, controller.signal, () => {
        nextRequest.current = report;
      });
      if (controller.signal.aborted) return;
      setResults(view);
      // The server keeps a finished practice until the next one, for a reload and to be saved.
      if (view.state === "failed") nextRequest.current = retry;
    } catch (failure) {
      if (!controller.signal.aborted) setResults({ state: "failed", message: messageOf(failure) });
    } finally {
      if (judging.current === controller) judging.current = null;
    }
  }

  const repeat = (id: string) => void start({ mode: "exam", repeat_of: id });
  if (exam) return (
    <div className="space-y-4">
      {error ? <p role="status">{error}</p> : null}
      <ExamRun key={exam.id} id={exam.id} initial={exam.session} ports={PORTS} changing={isStarting}
        onLeave={() => { setExam(null); setIsChanging(false); setError(null); }} onRepeat={repeat}
        onRetry={exam.job ? () => { if (exam.job) void start(exam.job); } : undefined} />
    </div>
  );

  const isFormShown = !isChecking && !saved && (talk === null || isChanging);
  return (
    <div className="space-y-6">
      {error ? <p role="alert" className="text-sm text-stop">{error}</p> : null}
      {isChecking ? <p role="status">Checking for an open practice…</p> : null}
      {saved ? (
        <section className="desk-card space-y-3" aria-label="Open practice">
          <p>
            You have {saved.isFinishing ? "a finished" : "an open"}{" "}
            {kindOf(saved.job)}.
          </p>
          <div className="flex flex-wrap gap-3">
            <Button disabled={isStarting} onClick={() => {
              openSound();
              void resolveSaved(true);
            }}>{saved.isFinishing ? "Show the result" : "Continue"}</Button>
            <Button variant="outline" disabled={isStarting} onClick={() => void resolveSaved(false)}>
              {saved.isFinishing ? "Close it" : "End it"}
            </Button>
          </div>
        </section>
      ) : null}
      {talk ? (
        <TalkPanel key={talk.getView().session.id} talk={talk} isChanging={isChanging}
          showingResults={results !== null} onEnd={() => void readResults()}
          onChangeJob={() => setIsChanging((shown) => !shown)} />
      ) : null}
      {practice && results ? (
        results.state === "taught" ? (
          <LessonSummary view={results} sessionId={practice.talk.getView().session.id}
            isDaily={practice.job.mode === "daily"}
            onLearnAgain={() => (practice.job.mode === "daily" ? setIsChanging(true) : void start(practice.job))} />
        ) : (
          <Results view={results} sessionId={practice.talk.getView().session.id} onRetry={() => void readResults()} onPractiseAgain={() => void start(practice.job)} />
        )
      ) : null}
      <div hidden={!isFormShown}>
        {isFormShown ? (
          <DailyPanel busy={isStarting} onStart={(jobKey) => void start({ mode: "daily", job_key: jobKey })} />
        ) : null}
        <JobForm isStarting={isStarting} isChange={talk !== null} canListen={canListen}
          isExampleShown={isExampleShown}
          onToggleExample={example ? () => setIsExampleShown((shown) => !shown) : undefined}
          onStart={(job) => void start(job)} />
        {isFormShown ? <ExamHistory busy={isStarting} onRepeat={repeat} /> : null}
      </div>
      {isFormShown && isExampleShown && example ? (
        <ExamplePractice example={example} canListen={canListen} />
      ) : null}
    </div>
  );
}
