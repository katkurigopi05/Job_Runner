"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { anyJobApi, getExample, type ExamplePracticeData, type JobChoice } from "@/lib/anyjob-api";
import { finish, report, retry, watchReport, type ReportView, type RequestReport } from "@/lib/anyjob-report";
import { AnyJobTalk } from "@/lib/anyjob-talk";
import { createVoice, openSound } from "@/lib/anyjob-voice";
import { loadVoiceChoice } from "@/lib/anyjob-voice-choice";
import { LiveAudioController } from "@/lib/interview-live-audio";
import { createUuid } from "@/lib/interview-live";
import { getLocalVoices } from "@/lib/interview-live-tts";
import { ExamplePractice } from "./example-practice";
import { JobForm } from "./job-form";
import { LessonSummary } from "./lesson-summary";
import { Results } from "./results";
import { TalkPanel } from "./talk-panel";

const messageOf = (error: unknown) =>
  error instanceof Error ? error.message : "Something went wrong. Try again.";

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
  const [practice, setPractice] = useState<{ talk: AnyJobTalk; job: JobChoice } | null>(null);
  const talk = practice?.talk ?? null;
  const [results, setResults] = useState<ReportView | null>(null);
  const judging = useRef<AbortController | null>(null);
  const nextRequest = useRef<RequestReport>(finish);
  const [isStarting, setIsStarting] = useState(false);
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
    // Chrome loads its voices only after they are first asked for.
    getLocalVoices();
    void loadVoiceChoice();
    const choices = choice;
    const open = current;
    function leave() {
      judging.current?.abort();
      choices.current += 1;
      // The page is gone, so nobody can read a failure; the server ends idle sessions.
      void open.current?.close().catch(() => undefined);
      open.current = null;
    }
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, []);

  async function start(job: JobChoice) {
    // Made while the press still counts, or the browser may keep it silent.
    openSound();
    void loadVoiceChoice();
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
      await old?.close();
    } catch (failure) {
      if (mine === choice.current) setError(`The last practice was not ended on the server: ${messageOf(failure)}`);
    }
    if (mine !== choice.current) return;
    try {
      const session = await anyJobApi.start(job);
      if (mine !== choice.current) {
        await anyJobApi.end(session.id);
        return;
      }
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

  async function readResults() {
    const active = current.current;
    if (!active || judging.current) return;
    active.finish();
    setIsChanging(false);
    setResults({ state: "judging", message: practice?.job.mode === "learn" ? "Summing up the lesson." : "Reading your answers." });
    const controller = new AbortController();
    judging.current = controller;
    try {
      const view = await watchReport(active.getView().session.id, nextRequest.current, controller.signal, () => {
        nextRequest.current = report;
      });
      if (controller.signal.aborted) return;
      setResults(view);
      if (view.state === "failed") nextRequest.current = retry;
      if (view.state === "ready" || view.state === "not_enough" || view.state === "taught") {
        void active.close().catch((failure: unknown) => {
          if (current.current === active) setError(`The practice could not be ended on the server. ${messageOf(failure)}`);
        });
      }
    } catch (failure) {
      if (!controller.signal.aborted) setResults({ state: "failed", message: messageOf(failure) });
    } finally {
      if (judging.current === controller) judging.current = null;
    }
  }

  const isFormShown = talk === null || isChanging;
  return (
    <div className="space-y-6">
      {error ? <p role="alert" className="text-sm text-stop">{error}</p> : null}
      {talk ? (
        <TalkPanel key={talk.getView().session.id} talk={talk} isChanging={isChanging}
          showingResults={results !== null} onEnd={() => void readResults()}
          onChangeJob={() => setIsChanging((shown) => !shown)} />
      ) : null}
      {practice && results ? (
        results.state === "taught" ? (
          <LessonSummary view={results} sessionId={practice.talk.getView().session.id} onLearnAgain={() => void start(practice.job)} />
        ) : (
          <Results view={results} sessionId={practice.talk.getView().session.id} onRetry={() => void readResults()} onPractiseAgain={() => void start(practice.job)} />
        )
      ) : null}
      <div hidden={!isFormShown}>
        <JobForm isStarting={isStarting} isChange={talk !== null} canListen={canListen}
          isExampleShown={isExampleShown}
          onToggleExample={example ? () => setIsExampleShown((shown) => !shown) : undefined}
          onStart={(job) => void start(job)} />
      </div>
      {isFormShown && isExampleShown && example ? (
        <ExamplePractice example={example} canListen={canListen} />
      ) : null}
    </div>
  );
}
