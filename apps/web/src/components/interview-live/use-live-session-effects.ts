"use client";

import { useEffect, type Dispatch, type MutableRefObject } from "react";
import {
  discardAudio,
  fetchSession,
  finalizeAnswer,
  isInterviewerTurn,
  runSessionAction,
  saveCheckpoint,
  type InterviewerTurn,
  type SessionTurn,
  type SessionView,
} from "@/lib/interview-live";
import type { LiveAudioController } from "@/lib/interview-live-audio";
import {
  planRecovery,
  toCheckpoint,
  type InterviewMachineAction,
  type InterviewMachineState,
} from "@/lib/interview-live-machine";
import { speakLocalQuestion, type SpeechHandle } from "@/lib/interview-live-tts";
import { clearAudioSentFlag, readAudioSentFlag } from "@/components/interview-live/use-live-media";

const CHECKPOINT_DEBOUNCE_MS = 900;

export function upsertTurn(turns: readonly SessionTurn[], nextTurn: SessionTurn): SessionTurn[] {
  const index = turns.findIndex((item) => item.seq === nextTurn.seq);
  if (index === -1) return [...turns, nextTurn];
  const copy = turns.slice();
  copy[index] = nextTurn;
  return copy;
}

export function lastInterviewerTurn(turns: readonly SessionTurn[]): InterviewerTurn | null {
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const turn = turns[i];
    if (isInterviewerTurn(turn)) return turn;
  }
  return null;
}

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export function useWorkletModeSync(params: {
  audioRef: MutableRefObject<LiveAudioController | null>;
  machine: InterviewMachineState;
  pushToTalk: boolean;
  pttHolding: boolean;
}) {
  const { audioRef, machine, pushToTalk, pttHolding } = params;
  useEffect(() => {
    const controller = audioRef.current;
    if (!controller?.isRunning()) return;
    if (machine.phase === "SPEAKING" && machine.inputMode === "voice" && !machine.micDenied) {
      controller.setMode("barge_in");
    } else if (
      machine.phase === "LISTENING" &&
      machine.inputMode === "voice" &&
      !machine.micDenied &&
      machine.openAnswerId !== null &&
      !machine.audioClosedForOpenAnswer
    ) {
      controller.setMode(pushToTalk ? (pttHolding ? "ptt_recording" : "ptt_idle") : "listening");
    } else {
      controller.setMode("idle");
    }
  }, [
    audioRef,
    machine.phase,
    machine.inputMode,
    machine.micDenied,
    machine.openAnswerId,
    machine.audioClosedForOpenAnswer,
    pushToTalk,
    pttHolding,
  ]);
}

export function useLocalSpeechEffect(params: {
  phase: InterviewMachineState["phase"];
  currentQuestion: InterviewerTurn | null;
  speakNonce: number;
  runTokenRef: MutableRefObject<number>;
  machineRef: MutableRefObject<InterviewMachineState>;
  selectedVoiceURIRef: MutableRefObject<string>;
  speechRateRef: MutableRefObject<number>;
  speechHandleRef: MutableRefObject<SpeechHandle | null>;
  dispatch: Dispatch<InterviewMachineAction>;
  createAnswerId: () => string;
}) {
  const {
    phase,
    currentQuestion,
    speakNonce,
    runTokenRef,
    machineRef,
    selectedVoiceURIRef,
    speechRateRef,
    speechHandleRef,
    dispatch,
    createAnswerId,
  } = params;

  useEffect(() => {
    if (phase !== "SPEAKING" || !currentQuestion) return;
    const token = runTokenRef.current;
    const handle = speakLocalQuestion({
      text: currentQuestion.text,
      voiceURI: selectedVoiceURIRef.current || undefined,
      rate: speechRateRef.current,
      onEnd: () => {
        if (runTokenRef.current === token && machineRef.current.phase === "SPEAKING") {
          dispatch({ type: "SPEAK_FINISHED", openAnswerId: createAnswerId() });
        }
      },
      onError: () => {
        if (runTokenRef.current === token && machineRef.current.phase === "SPEAKING") {
          dispatch({ type: "SPEAK_FINISHED", openAnswerId: createAnswerId() });
        }
      },
    });
    speechHandleRef.current = handle;
    if (!handle.spoken) {
      dispatch({ type: "SPEAK_FINISHED", openAnswerId: createAnswerId() });
    }
    return () => {
      handle.cancel();
      if (speechHandleRef.current === handle) speechHandleRef.current = null;
    };
  }, [
    phase,
    currentQuestion,
    speakNonce,
    runTokenRef,
    machineRef,
    selectedVoiceURIRef,
    speechRateRef,
    speechHandleRef,
    dispatch,
    createAnswerId,
  ]);
}

export function useCheckpointSync(params: {
  machine: InterviewMachineState;
  machineRef: MutableRefObject<InterviewMachineState>;
  sessionState: SessionView["state"] | undefined;
  lastSavedCheckpointKeyRef: MutableRefObject<string>;
}) {
  const { machine, machineRef, sessionState, lastSavedCheckpointKeyRef } = params;
  const { sessionId, phase, openAnswerId } = machine;

  useEffect(() => {
    const checkpoint = toCheckpoint({
      ...machineRef.current,
      sessionId,
      phase,
      openAnswerId,
    });
    if (!sessionId || !checkpoint || sessionState === "completed" || phase === "COMPLETED") {
      return;
    }
    const key = `${sessionId}:${checkpoint.phase}:${checkpoint.open_answer_id ?? ""}`;
    if (key === lastSavedCheckpointKeyRef.current) return;

    const timer = window.setTimeout(() => {
      if (machineRef.current.sessionId !== sessionId) return;
      if (machineRef.current.phase === "COMPLETED" || machineRef.current.phase === "IDLE") return;
      lastSavedCheckpointKeyRef.current = key;
      void saveCheckpoint(sessionId, checkpoint).catch(() => {
        if (lastSavedCheckpointKeyRef.current === key) lastSavedCheckpointKeyRef.current = "";
      });
    }, CHECKPOINT_DEBOUNCE_MS);

    return () => window.clearTimeout(timer);
  }, [sessionId, phase, openAnswerId, machineRef, sessionState, lastSavedCheckpointKeyRef]);
}

export function useKeyboardShortcuts(params: {
  machineRef: MutableRefObject<InterviewMachineState>;
  pushToTalk: boolean;
  pttHolding: boolean;
  setPttHolding: (holding: boolean) => void;
  onPause: () => Promise<void>;
  onResume: () => Promise<void>;
  onFinishSpokenAnswer: () => Promise<void>;
}) {
  const {
    machineRef,
    pushToTalk,
    pttHolding,
    setPttHolding,
    onPause,
    onResume,
    onFinishSpokenAnswer,
  } = params;

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      const current = machineRef.current;
      if (!current.sessionId || current.phase === "IDLE" || current.phase === "COMPLETED") return;
      if (event.key === "Escape") {
        if (isEditableElement(event.target)) return;
        event.preventDefault();
        if (current.phase === "PAUSED") void onResume();
        else if (["SPEAKING", "LISTENING", "THINKING", "TRANSCRIBING"].includes(current.phase)) {
          void onPause();
        }
        return;
      }
      if (
        event.code === "Space" &&
        !event.repeat &&
        pushToTalk &&
        current.inputMode === "voice" &&
        current.phase === "LISTENING" &&
        !isEditableElement(event.target) &&
        !(event.target instanceof HTMLButtonElement)
      ) {
        event.preventDefault();
        setPttHolding(true);
      }
    }

    function onKeyUp(event: KeyboardEvent) {
      if (event.code !== "Space" || !pttHolding) return;
      event.preventDefault();
      setPttHolding(false);
      void onFinishSpokenAnswer();
    }

    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
    };
  }, [machineRef, onFinishSpokenAnswer, onPause, onResume, pushToTalk, pttHolding, setPttHolding]);
}

export function useSessionRecovery(params: {
  urlSessionId: string | null;
  loadedSessionIdRef: MutableRefObject<string | null>;
  runTokenRef: MutableRefObject<number>;
  machineRef: MutableRefObject<InterviewMachineState>;
  cancelActiveSpeech: () => void;
  ensureVoiceMicrophone: () => Promise<boolean>;
  fetchNextAndPresent: (sessionId: string, token: number) => Promise<void>;
  loadReportForSession: (sessionId: string, token: number) => Promise<void>;
  setSession: (updater: SessionView | null | ((prev: SessionView | null) => SessionView | null)) => void;
  setElapsedS: (seconds: number) => void;
  setRemainingS: (seconds: number) => void;
  setCurrentQuestion: (turn: InterviewerTurn | null) => void;
  clearReport: () => void;
  dispatch: Dispatch<InterviewMachineAction>;
}) {
  const {
    urlSessionId,
    loadedSessionIdRef,
    runTokenRef,
    machineRef,
    cancelActiveSpeech,
    ensureVoiceMicrophone,
    fetchNextAndPresent,
    loadReportForSession,
    setSession,
    setElapsedS,
    setRemainingS,
    setCurrentQuestion,
    clearReport,
    dispatch,
  } = params;

  useEffect(() => {
    if (!urlSessionId || loadedSessionIdRef.current === urlSessionId) return;
    let cancelled = false;
    const token = runTokenRef.current + 1;
    runTokenRef.current = token;
    const isStale = () => cancelled || runTokenRef.current !== token;

    void (async () => {
      cancelActiveSpeech();
      clearReport();
      dispatch({ type: "RECOVERY_START", sessionId: urlSessionId });

      try {
        let loaded = await fetchSession(urlSessionId);
        if (isStale()) return;
        setSession(loaded);
        setElapsedS(loaded.elapsed_s);
        setRemainingS(loaded.remaining_s);
        setCurrentQuestion(lastInterviewerTurn(loaded.turns));

        const hasBufferedAudio = readAudioSentFlag(
          urlSessionId,
          loaded.checkpoint?.open_answer_id ?? null,
        );
        const plan = planRecovery(loaded, hasBufferedAudio);
        dispatch({ type: "RECOVERY_LOADED", session: loaded, hasBufferedAudio });

        if (plan.action === "load_report") {
          loadedSessionIdRef.current = urlSessionId;
          dispatch({ type: "RECOVERY_COMPLETE", nextPhase: "COMPLETED" });
          await loadReportForSession(urlSessionId, token);
          return;
        }
        if (plan.action === "none") {
          loadedSessionIdRef.current = urlSessionId;
          clearAudioSentFlag(urlSessionId, loaded.checkpoint?.open_answer_id ?? null);
          dispatch({
            type: "RECOVERY_COMPLETE",
            nextPhase: "PAUSED",
            currentQuestionSeq: plan.questionSeq,
            openAnswerId: null,
            pausedFrom: plan.pausedFrom,
            audioSentForOpenAnswer: false,
          });
          return;
        }
        if (loaded.state === "created") {
          loaded = await runSessionAction(urlSessionId, "start");
          if (isStale()) return;
          setSession(loaded);
          setElapsedS(loaded.elapsed_s);
          setRemainingS(loaded.remaining_s);
        }
        if (
          plan.action === "finalize_open_answer" &&
          plan.openAnswerId &&
          plan.questionSeq !== null
        ) {
          try {
            const finalized = await finalizeAnswer(urlSessionId, plan.openAnswerId, {
              question_seq: plan.questionSeq,
              text: null,
            });
            if (isStale()) return;
            clearAudioSentFlag(urlSessionId, plan.openAnswerId);
            setSession((prev) =>
              prev ? { ...prev, turns: upsertTurn(prev.turns, finalized) } : prev,
            );
          } catch {
            clearAudioSentFlag(urlSessionId, plan.openAnswerId);
            await discardAudio(urlSessionId, plan.openAnswerId).catch(() => undefined);
          }
        } else if (plan.action === "discard_open_answer" && plan.openAnswerId) {
          clearAudioSentFlag(urlSessionId, plan.openAnswerId);
          await discardAudio(urlSessionId, plan.openAnswerId).catch(() => undefined);
        }

        if (isStale()) return;
        if (machineRef.current.inputMode === "voice" && !machineRef.current.micDenied) {
          await ensureVoiceMicrophone();
        }
        if (isStale()) return;
        loadedSessionIdRef.current = urlSessionId;
        dispatch({ type: "RECOVERY_COMPLETE", nextPhase: "THINKING", openAnswerId: null });
        await fetchNextAndPresent(urlSessionId, token);
      } catch (err) {
        if (isStale()) return;
        dispatch({
          type: "RECOVERY_FAILED",
          error: err instanceof Error ? err.message : "Could not recover the requested session.",
        });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [
    urlSessionId,
    loadedSessionIdRef,
    runTokenRef,
    machineRef,
    cancelActiveSpeech,
    clearReport,
    dispatch,
    ensureVoiceMicrophone,
    fetchNextAndPresent,
    loadReportForSession,
    setCurrentQuestion,
    setElapsedS,
    setRemainingS,
    setSession,
  ]);
}
