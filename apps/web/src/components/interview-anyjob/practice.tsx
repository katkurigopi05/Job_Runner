"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { anyJobApi, type JobChoice } from "@/lib/anyjob-api";
import { AnyJobTalk } from "@/lib/anyjob-talk";
import { createVoice, openSound } from "@/lib/anyjob-voice";
import { loadVoiceChoice } from "@/lib/anyjob-voice-choice";
import { LiveAudioController } from "@/lib/interview-live-audio";
import { createUuid } from "@/lib/interview-live";
import { getLocalVoices } from "@/lib/interview-live-tts";
import { JobForm } from "./job-form";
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
  const [talk, setTalk] = useState<AnyJobTalk | null>(null);
  const [isStarting, setIsStarting] = useState(false);
  const [isChanging, setIsChanging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canListen = useCanListen(talk);
  const current = useRef<AnyJobTalk | null>(null);
  /** Rises with every choice, so a session that opens late for an older one is ended. */
  const choice = useRef(0);

  useEffect(() => {
    // Chrome loads its voices only after they are first asked for.
    getLocalVoices();
    void loadVoiceChoice();
    const choices = choice;
    const open = current;
    return () => {
      choices.current += 1;
      // The page is gone, so nobody can read a failure; the server ends idle sessions.
      void open.current?.close().catch(() => undefined);
      open.current = null;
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
    setTalk(null);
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
      setTalk(next);
      setIsChanging(false);
      next.open();
    } catch (failure) {
      if (mine === choice.current) setError(messageOf(failure));
    } finally {
      if (mine === choice.current) setIsStarting(false);
    }
  }

  const isFormShown = talk === null || isChanging;
  return (
    <div className="space-y-6">
      {error ? <p role="alert" className="text-sm text-stop">{error}</p> : null}
      {talk ? (
        <TalkPanel key={talk.getView().session.id} talk={talk} isChanging={isChanging}
          onChangeJob={() => setIsChanging((shown) => !shown)} />
      ) : null}
      <div hidden={!isFormShown}>
        <JobForm isStarting={isStarting} isChange={talk !== null} canListen={canListen}
          onStart={(job) => void start(job)} />
      </div>
    </div>
  );
}
