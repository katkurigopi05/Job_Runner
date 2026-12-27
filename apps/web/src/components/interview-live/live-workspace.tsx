"use client";

import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { ActiveStage } from "@/components/interview-live/active-stage";
import { AnswerAudioUploadQueue } from "@/components/interview-live/audio-upload-queue";
import { ReportView } from "@/components/interview-live/report-view";
import { SetupPanel } from "@/components/interview-live/setup-panel";
import {
  clearAudioSentFlag,
  markAudioSent,
  useLiveMedia,
} from "@/components/interview-live/use-live-media";
import {
  upsertTurn,
  useCheckpointSync,
  useKeyboardShortcuts,
  useLocalSpeechEffect,
  useSessionRecovery,
  useWorkletModeSync,
} from "@/components/interview-live/use-live-session-effects";
import {
  InterviewLiveApiError,
  correctTurn,
  createSession,
  createUuid,
  discardAudio,
  fetchSession,
  fetchSessionReport,
  finalizeAnswer,
  isAudioChunkConflict,
  isRetryableAudioError,
  requestNextQuestion,
  runSessionAction,
  uploadAudioChunkWithRetry,
  type CandidateTurn,
  type InterviewerTurn,
  type SessionCreate,
  type SessionReport,
  type SessionView,
} from "@/lib/interview-live";
import { isPermissionDeniedError } from "@/lib/interview-live-audio";
import {
  initialMachineState,
  interviewMachineReducer,
  shouldCaptureAudio,
  type InterviewMachineState,
} from "@/lib/interview-live-machine";

import type { LivePageData } from "@/lib/interview-page-data";

export function LiveInterviewWorkspace({ initial }: { initial: LivePageData }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const urlSessionId = searchParams.get("session")?.trim() || null;
  const urlApplicationId = searchParams.get("application")?.trim() || "";
  const urlPlanId = searchParams.get("plan")?.trim() || "";
  const urlResumeId = searchParams.get("resume")?.trim() || "";

  const [machine, dispatch] = useReducer(interviewMachineReducer, undefined, initialMachineState);
  const machineRef = useRef<InterviewMachineState>(machine);
  machineRef.current = machine;

  const media = useLiveMedia(machine.phase);
  const {
    audioRef,
    speechHandleRef,
    localVoicesRef,
    selectedVoiceURIRef,
    speechRateRef,
    selectedDeviceIdRef,
    getAudioController,
    cancelActiveSpeech,
    refreshDevices,
    pushWaveformSample,
    stopCamera,
    stopMicTest,
  } = media;

  const { applications, resumes } = initial;
  const readiness = initial.readiness.data ?? null;
  const readinessError = initial.readiness.error ?? null;

  const [session, setSession] = useState<SessionView | null>(null);
  const [currentQuestion, setCurrentQuestion] = useState<InterviewerTurn | null>(null);
  const [report, setReport] = useState<SessionReport | null>(null);
  const [reportLoading, setReportLoading] = useState<boolean>(false);
  const [reportError, setReportError] = useState<string | null>(null);
  const [elapsedS, setElapsedS] = useState<number>(0);
  const [remainingS, setRemainingS] = useState<number>(0);
  const [actionBusy, setActionBusy] = useState<boolean>(false);
  const [speakNonce, setSpeakNonce] = useState<number>(0);
  const [pushToTalk, setPushToTalk] = useState<boolean>(false);
  const [pttHolding, setPttHolding] = useState<boolean>(false);
  const [audioGapNotice, setAudioGapNotice] = useState<string | null>(null);

  const runTokenRef = useRef<number>(0);
  const loadedSessionIdRef = useRef<string | null>(null);
  const uploadQueueRef = useRef<AnswerAudioUploadQueue | null>(null);
  const activeAnswerIdRef = useRef<string | null>(null);
  const closedAnswerIdsRef = useRef<Set<string>>(new Set());
  const finalizingAnswerRef = useRef<string | null>(null);
  const lastSavedCheckpointKeyRef = useRef<string>("");
  const finishSpokenRef = useRef<() => void>(() => {});
  const bargeInRef = useRef<() => void>(() => {});

  const clearReport = useCallback(() => {
    setReport(null);
    setReportError(null);
  }, []);

  const loadReportForSession = useCallback(async (sessionId: string, token: number) => {
    setReportLoading(true);
    setReportError(null);
    try {
      const loaded = await fetchSessionReport(sessionId);
      if (runTokenRef.current !== token) return;
      setReport(loaded);
    } catch (err) {
      if (runTokenRef.current !== token) return;
      setReportError(err instanceof Error ? err.message : "Could not load session report.");
    } finally {
      if (runTokenRef.current === token) setReportLoading(false);
    }
  }, []);

  useEffect(() => {
    const tokenRef = runTokenRef;
    const activeAudioRef = audioRef;
    return () => {
      tokenRef.current += 1;
      cancelActiveSpeech();
      uploadQueueRef.current?.abort();
      uploadQueueRef.current = null;
      void activeAudioRef.current?.stop();
      stopCamera();
    };
  }, [audioRef, cancelActiveSpeech, stopCamera]);

  useEffect(() => {
    function onOnline() {
      void uploadQueueRef.current?.retryPending();
    }
    window.addEventListener("online", onOnline);
    return () => window.removeEventListener("online", onOnline);
  }, []);

  const handleSessionCompletedFromApi = useCallback(
    async (sessionId: string, token: number) => {
      cancelActiveSpeech();
      uploadQueueRef.current?.abort();
      await audioRef.current?.stop();
      try {
        const refreshed = await fetchSession(sessionId);
        if (runTokenRef.current !== token) return;
        setSession(refreshed);
        setElapsedS(refreshed.elapsed_s);
        setRemainingS(refreshed.remaining_s);
        if (refreshed.state === "completed") {
          dispatch({ type: "COMPLETE" });
          await loadReportForSession(sessionId, token);
        }
      } catch {
        // Keep existing error visible if refresh fails.
      }
    },
    [audioRef, cancelActiveSpeech, loadReportForSession],
  );

  const createUploadQueue = useCallback(
    (sessionId: string, answerId: string) => {
      const token = runTokenRef.current;
      return new AnswerAudioUploadQueue({
        uploadChunk: (seq, pcm, signal, callbacks) =>
          uploadAudioChunkWithRetry(sessionId, answerId, seq, pcm, {
            maxRetries: 3,
            baseDelayMs: 300,
            signal,
            onAttemptFailed: callbacks.onAttemptFailed,
            onRecovered: callbacks.onRecovered,
          }),
        isConflictError: isAudioChunkConflict,
        isRetryableError: isRetryableAudioError,
        onConnectionStatus: (status) => {
          if (runTokenRef.current !== token || activeAnswerIdRef.current !== answerId) return;
          dispatch({ type: "CONNECTION_STATUS", status });
        },
        onPartial: (partial) => {
          if (
            runTokenRef.current !== token ||
            activeAnswerIdRef.current !== answerId ||
            closedAnswerIdsRef.current.has(answerId)
          ) {
            return;
          }
          markAudioSent(sessionId, answerId);
          dispatch({
            type: "AUDIO_CHUNK_ACK",
            partial: {
              answerId: partial.answer_id,
              seq: partial.seq,
              text: partial.text,
              stableText: partial.stable_text,
              audioS: partial.audio_s,
              live: partial.live,
            },
          });
        },
        onConflict: () => {
          // 409 invalid_state is final for this answer (already finalized or discarded):
          // stop sending chunks for it without retrying or marking connection offline.
          closedAnswerIdsRef.current.add(answerId);
          if (runTokenRef.current !== token || activeAnswerIdRef.current !== answerId) return;
          audioRef.current?.setMode("idle");
          setPttHolding(false);
          dispatch({ type: "AUDIO_ANSWER_CLOSED", answerId });
        },
      });
    },
    [audioRef],
  );

  const enqueueAudioChunk = useCallback((pcm: Uint8Array) => {
    const current = machineRef.current;
    if (!shouldCaptureAudio(current)) return;
    const answerId = current.openAnswerId;
    if (!answerId || activeAnswerIdRef.current !== answerId) return;
    if (closedAnswerIdsRef.current.has(answerId)) return;
    uploadQueueRef.current?.enqueue(pcm);
  }, []);

  const ensureVoiceMicrophone = useCallback(async (): Promise<boolean> => {
    const controller = getAudioController();
    if (controller.isRunning()) return true;
    try {
      await controller.start({
        deviceId: selectedDeviceIdRef.current || undefined,
        onChunk: (pcm) => enqueueAudioChunk(pcm),
        onLevel: (sample) => pushWaveformSample(sample.rms, sample.speaking, sample.calibrating),
        onEndOfSpeech: () => finishSpokenRef.current(),
        onBargeIn: () => bargeInRef.current(),
      });
      await refreshDevices();
      return true;
    } catch (err) {
      const denied = isPermissionDeniedError(err);
      dispatch({
        type: "MIC_DENIED",
        error: denied
          ? "Microphone permission was denied. Switch to Type instead to keep going."
          : err instanceof Error
            ? `${err.message} You can type your answers instead.`
            : "Could not start microphone capture. You can type your answers instead.",
      });
      return false;
    }
  }, [
    enqueueAudioChunk,
    getAudioController,
    pushWaveformSample,
    refreshDevices,
    selectedDeviceIdRef,
  ]);

  const fetchNextAndPresent = useCallback(
    async (sessionId: string, token: number) => {
      try {
        const turn = await requestNextQuestion(sessionId);
        if (runTokenRef.current !== token) return;
        setSession((prev) => (prev ? { ...prev, turns: upsertTurn(prev.turns, turn) } : prev));
        setCurrentQuestion(turn);
        if (localVoicesRef.current.length > 0) {
          dispatch({ type: "QUESTION_RECEIVED", questionSeq: turn.seq, speak: true });
          setSpeakNonce((n) => n + 1);
        } else {
          dispatch({
            type: "QUESTION_RECEIVED",
            questionSeq: turn.seq,
            speak: false,
            openAnswerId: createUuid(),
          });
        }
      } catch (err) {
        if (runTokenRef.current !== token) return;
        if (err instanceof InterviewLiveApiError && err.code === "invalid_state") {
          await handleSessionCompletedFromApi(sessionId, token);
          return;
        }
        dispatch({
          type: "SET_ERROR",
          error: err instanceof Error ? err.message : "Could not load the next question.",
        });
      }
    },
    [handleSessionCompletedFromApi, localVoicesRef],
  );

  const handleFinishSession = useCallback(async () => {
    const sessionId = machineRef.current.sessionId;
    if (!sessionId || actionBusy) return;
    const token = runTokenRef.current;
    setActionBusy(true);
    setPttHolding(false);
    cancelActiveSpeech();
    uploadQueueRef.current?.abort();
    closedAnswerIdsRef.current.clear();
    await audioRef.current?.stop();
    try {
      const finished = await runSessionAction(sessionId, "finish");
      if (runTokenRef.current !== token) return;
      setSession(finished);
      setElapsedS(finished.elapsed_s);
      setRemainingS(finished.remaining_s);
      dispatch({ type: "COMPLETE" });
      await loadReportForSession(sessionId, token);
    } catch (err) {
      if (runTokenRef.current !== token) return;
      dispatch({
        type: "SET_ERROR",
        error: err instanceof Error ? err.message : "Could not finish the interview session.",
      });
    } finally {
      if (runTokenRef.current === token) setActionBusy(false);
    }
  }, [actionBusy, audioRef, cancelActiveSpeech, loadReportForSession]);

  const handleFinishSpokenAnswer = useCallback(async () => {
    const current = machineRef.current;
    if (current.phase !== "LISTENING") return;
    const sessionId = current.sessionId;
    const answerId = current.openAnswerId;
    const questionSeq = current.currentQuestionSeq;
    if (!sessionId || !answerId || questionSeq === null) return;
    if (finalizingAnswerRef.current === answerId) return;

    finalizingAnswerRef.current = answerId;
    const token = runTokenRef.current;
    setPttHolding(false);
    dispatch({ type: "END_OF_ANSWER" });

    try {
      const controller = audioRef.current;
      if (controller?.isRunning()) {
        if (!current.audioClosedForOpenAnswer && !closedAnswerIdsRef.current.has(answerId)) {
          await controller.flush();
        }
        controller.setMode("idle");
      }
      const drain = uploadQueueRef.current
        ? await uploadQueueRef.current.drainBeforeFinalize()
        : { deliveredCount: 0, lostSeqs: [], closedByConflict: false };
      if (runTokenRef.current !== token) return;

      if (drain.lostSeqs.length > 0 && drain.deliveredCount === 0 && !drain.closedByConflict) {
        dispatch({
          type: "FINALIZE_FAILED",
          error:
            "None of your spoken answer was received while offline. Retake your answer or switch to Type instead.",
        });
        return;
      }

      const candidateTurn: CandidateTurn = await finalizeAnswer(sessionId, answerId, {
        question_seq: questionSeq,
        text: null,
      });
      if (runTokenRef.current !== token) return;
      clearAudioSentFlag(sessionId, answerId);
      if (drain.lostSeqs.length > 0) {
        const count = drain.lostSeqs.length;
        setAudioGapNotice(
          `Part of your previous answer (${count} audio ${count === 1 ? "segment" : "segments"}) was not received while offline. Review and correct the transcript below, or switch to Type instead.`,
        );
      }
      setSession((prev) =>
        prev ? { ...prev, turns: upsertTurn(prev.turns, candidateTurn) } : prev,
      );
      dispatch({ type: "ANSWER_FINALIZED" });
      await fetchNextAndPresent(sessionId, token);
    } catch (err) {
      if (runTokenRef.current !== token) return;
      if (err instanceof InterviewLiveApiError && err.code === "invalid_state") {
        await handleSessionCompletedFromApi(sessionId, token);
        return;
      }
      dispatch({
        type: "FINALIZE_FAILED",
        error:
          err instanceof Error
            ? err.message
            : "Could not finalize answer. Try speaking again or switch to Type instead.",
      });
    } finally {
      if (finalizingAnswerRef.current === answerId) finalizingAnswerRef.current = null;
    }
  }, [audioRef, fetchNextAndPresent, handleSessionCompletedFromApi]);

  const handleBargeIn = useCallback(() => {
    if (machineRef.current.phase !== "SPEAKING") return;
    cancelActiveSpeech();
    dispatch({ type: "BARGE_IN", openAnswerId: createUuid() });
  }, [cancelActiveSpeech]);

  finishSpokenRef.current = () => {
    void handleFinishSpokenAnswer();
  };
  bargeInRef.current = handleBargeIn;

  useEffect(() => {
    const nextId = machine.openAnswerId;
    const sessionId = machine.sessionId;
    if (nextId !== activeAnswerIdRef.current) {
      uploadQueueRef.current?.abort();
      activeAnswerIdRef.current = nextId;
      uploadQueueRef.current =
        nextId && sessionId ? createUploadQueue(sessionId, nextId) : null;
    }
  }, [createUploadQueue, machine.openAnswerId, machine.sessionId]);

  useWorkletModeSync({ audioRef, machine, pushToTalk, pttHolding });
  useLocalSpeechEffect({
    phase: machine.phase,
    currentQuestion,
    speakNonce,
    runTokenRef,
    machineRef,
    selectedVoiceURIRef,
    speechRateRef,
    speechHandleRef,
    dispatch,
    createAnswerId: createUuid,
  });
  useCheckpointSync({
    machine,
    machineRef,
    sessionState: session?.state,
    lastSavedCheckpointKeyRef,
  });
  useSessionRecovery({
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
  });

  const timerActive =
    session?.state === "active" &&
    machine.phase !== "PAUSED" &&
    machine.phase !== "COMPLETED" &&
    machine.phase !== "IDLE" &&
    machine.phase !== "PREPARING" &&
    machine.phase !== "RECOVERING";

  useEffect(() => {
    if (!timerActive) return;
    const id = window.setInterval(() => {
      setElapsedS((prev) => prev + 1);
      setRemainingS((prev) => {
        const next = Math.max(0, prev - 1);
        if (next === 0 && prev > 0) void handleFinishSession();
        return next;
      });
    }, 1000);
    return () => window.clearInterval(id);
  }, [timerActive, handleFinishSession]);

  const handleStartSession = useCallback(
    async (payload: SessionCreate) => {
      const token = runTokenRef.current + 1;
      runTokenRef.current = token;
      await stopMicTest();
      closedAnswerIdsRef.current.clear();
      setAudioGapNotice(null);
      clearReport();
      setCurrentQuestion(null);
      lastSavedCheckpointKeyRef.current = "";
      dispatch({ type: "PREPARE_START" });

      try {
        const created = await createSession(payload);
        if (runTokenRef.current !== token) return;
        const started = await runSessionAction(created.id, "start");
        if (runTokenRef.current !== token) return;

        loadedSessionIdRef.current = started.id;
        setSession(started);
        setElapsedS(started.elapsed_s);
        setRemainingS(started.remaining_s);
        router.replace(`/interview/live?session=${encodeURIComponent(started.id)}`, {
          scroll: false,
        });
        dispatch({ type: "SESSION_STARTED", sessionId: started.id });

        if (machineRef.current.inputMode === "voice" && !machineRef.current.micDenied) {
          await ensureVoiceMicrophone();
        }
        if (runTokenRef.current !== token) return;
        await fetchNextAndPresent(started.id, token);
      } catch (err) {
        if (runTokenRef.current !== token) return;
        dispatch({
          type: "PREPARE_FAILED",
          error: err instanceof Error ? err.message : "Could not start the interview session.",
        });
      }
    },
    [clearReport, ensureVoiceMicrophone, fetchNextAndPresent, router, stopMicTest],
  );

  const handleDiscardSpokenAnswer = useCallback(async () => {
    const current = machineRef.current;
    if (current.phase !== "LISTENING" || !current.sessionId || !current.openAnswerId) return;
    const oldAnswerId = current.openAnswerId;
    setPttHolding(false);
    uploadQueueRef.current?.abort();
    clearAudioSentFlag(current.sessionId, oldAnswerId);
    audioRef.current?.setMode("idle");
    await discardAudio(current.sessionId, oldAnswerId).catch(() => undefined);
    dispatch({ type: "DISCARD_ANSWER", nextOpenAnswerId: createUuid() });
  }, [audioRef]);

  const handleSubmitTypedAnswer = useCallback(
    async (text: string) => {
      const current = machineRef.current;
      if (current.phase !== "LISTENING" || !current.sessionId || current.currentQuestionSeq === null) {
        return;
      }
      const token = runTokenRef.current;
      const answerId = current.openAnswerId ?? createUuid();
      const questionSeq = current.currentQuestionSeq;
      dispatch({ type: "END_OF_ANSWER" });

      try {
        const turn = await finalizeAnswer(current.sessionId, answerId, {
          question_seq: questionSeq,
          text,
        });
        if (runTokenRef.current !== token) return;
        clearAudioSentFlag(current.sessionId, answerId);
        setSession((prev) => (prev ? { ...prev, turns: upsertTurn(prev.turns, turn) } : prev));
        dispatch({ type: "ANSWER_FINALIZED" });
        await fetchNextAndPresent(current.sessionId, token);
      } catch (err) {
        if (runTokenRef.current !== token) return;
        if (err instanceof InterviewLiveApiError && err.code === "invalid_state") {
          await handleSessionCompletedFromApi(current.sessionId, token);
          return;
        }
        dispatch({
          type: "FINALIZE_FAILED",
          error: err instanceof Error ? err.message : "Could not submit typed answer.",
        });
      }
    },
    [fetchNextAndPresent, handleSessionCompletedFromApi],
  );

  const handlePause = useCallback(async () => {
    const current = machineRef.current;
    if (!current.sessionId || current.phase === "PAUSED" || actionBusy) return;
    const token = runTokenRef.current;
    setActionBusy(true);
    setPttHolding(false);
    cancelActiveSpeech();
    uploadQueueRef.current?.abort();
    clearAudioSentFlag(current.sessionId, current.openAnswerId);
    audioRef.current?.setMode("idle");
    dispatch({ type: "PAUSE" });
    try {
      const paused = await runSessionAction(current.sessionId, "pause");
      if (runTokenRef.current !== token) return;
      setSession(paused);
      setElapsedS(paused.elapsed_s);
      setRemainingS(paused.remaining_s);
      const qSeq = current.currentQuestionSeq;
      const saved =
        qSeq !== null && paused.turns.some((t) => "answer_id" in t && t.question_seq === qSeq);
      if (current.phase === "TRANSCRIBING" && !saved) {
        setAudioGapNotice(
          "Your answer in progress was discarded when you paused. You can answer again after resuming.",
        );
      }
    } catch (err) {
      if (runTokenRef.current !== token) return;
      dispatch({
        type: "SET_ERROR",
        error: err instanceof Error ? err.message : "Could not pause the session.",
      });
    } finally {
      if (runTokenRef.current === token) setActionBusy(false);
    }
  }, [actionBusy, audioRef, cancelActiveSpeech]);

  const handleResume = useCallback(async () => {
    const current = machineRef.current;
    if (!current.sessionId || current.phase !== "PAUSED" || actionBusy) return;
    const token = runTokenRef.current;
    const returnPhase = current.pausedFrom ?? "THINKING";
    setActionBusy(true);
    try {
      const resumed = await runSessionAction(current.sessionId, "resume");
      if (runTokenRef.current !== token) return;
      setSession(resumed);
      setElapsedS(resumed.elapsed_s);
      setRemainingS(resumed.remaining_s);
      dispatch({ type: "RESUME", openAnswerId: createUuid() });

      if (machineRef.current.inputMode === "voice" && !machineRef.current.micDenied) {
        await ensureVoiceMicrophone();
      }
      if (runTokenRef.current !== token) return;
      if (returnPhase === "SPEAKING") setSpeakNonce((n) => n + 1);
      else if (returnPhase === "THINKING" || returnPhase === "TRANSCRIBING") {
        await fetchNextAndPresent(current.sessionId, token);
      }
    } catch (err) {
      if (runTokenRef.current !== token) return;
      dispatch({
        type: "SET_ERROR",
        error: err instanceof Error ? err.message : "Could not resume the session.",
      });
    } finally {
      if (runTokenRef.current === token) setActionBusy(false);
    }
  }, [actionBusy, ensureVoiceMicrophone, fetchNextAndPresent]);

  const handleReplayQuestion = useCallback(() => {
    if (!currentQuestion || localVoicesRef.current.length === 0) return;
    cancelActiveSpeech();
    dispatch({ type: "REPLAY_QUESTION" });
    setSpeakNonce((n) => n + 1);
  }, [cancelActiveSpeech, currentQuestion, localVoicesRef]);

  const handleSwitchInputMode = useCallback(
    async (mode: "voice" | "typed") => {
      if (mode === "voice" && machineRef.current.micDenied) return;
      setPttHolding(false);
      dispatch({ type: "SET_INPUT_MODE", mode });
      if (mode === "voice" && machineRef.current.sessionId) {
        await ensureVoiceMicrophone();
      } else {
        audioRef.current?.setMode("idle");
      }
    },
    [audioRef, ensureVoiceMicrophone],
  );

  const handleCorrectTurn = useCallback(async (seq: number, text: string) => {
    const sessionId = machineRef.current.sessionId;
    if (!sessionId) return;
    const updated = await correctTurn(sessionId, seq, { text });
    setSession((prev) => (prev ? { ...prev, turns: upsertTurn(prev.turns, updated) } : prev));
  }, []);

  const handleStartNew = useCallback(async () => {
    runTokenRef.current += 1;
    loadedSessionIdRef.current = null;
    lastSavedCheckpointKeyRef.current = "";
    cancelActiveSpeech();
    uploadQueueRef.current?.abort();
    uploadQueueRef.current = null;
    closedAnswerIdsRef.current.clear();
    setAudioGapNotice(null);
    await audioRef.current?.stop();
    setSession(null);
    setCurrentQuestion(null);
    clearReport();
    setPttHolding(false);
    dispatch({ type: "RESET" });
    router.replace("/interview/live", { scroll: false });
  }, [audioRef, cancelActiveSpeech, clearReport, router]);

  useKeyboardShortcuts({
    machineRef,
    pushToTalk,
    pttHolding,
    setPttHolding,
    onPause: handlePause,
    onResume: handleResume,
    onFinishSpokenAnswer: handleFinishSpokenAnswer,
  });

  if (machine.phase === "IDLE" || machine.phase === "PREPARING") {
    return (
      <SetupPanel
        readiness={readiness}
        readinessError={readinessError}
        applications={applications}
        resumes={resumes}
        initialApplicationId={urlApplicationId}
        initialPlanId={urlPlanId}
        initialResumeId={urlResumeId}
        localVoices={media.localVoices}
        selectedVoiceURI={media.selectedVoiceURI}
        onSelectVoiceURI={media.setSelectedVoiceURI}
        speechRate={media.speechRate}
        onChangeSpeechRate={media.setSpeechRate}
        devices={media.devices}
        selectedDeviceId={media.selectedDeviceId}
        onSelectDeviceId={media.setSelectedDeviceId}
        micTestActive={media.micTestActive}
        micTestLevel={media.micTestLevel}
        micTestSpeaking={media.micTestSpeaking}
        micError={media.micTestError}
        onToggleMicTest={() => void media.handleToggleMicTest()}
        cameraEnabled={media.cameraEnabled}
        cameraError={media.cameraError}
        cameraVideoRef={media.cameraVideoRef}
        onToggleCamera={(enabled) => void media.handleToggleCamera(enabled)}
        starting={machine.phase === "PREPARING"}
        error={machine.error}
        onStart={(config) => void handleStartSession(config)}
      />
    );
  }

  if (machine.phase === "COMPLETED") {
    return (
      <ReportView
        session={session}
        report={report}
        readiness={readiness}
        loading={reportLoading}
        error={reportError}
        onReportUpdated={setReport}
        onStartNew={() => void handleStartNew()}
      />
    );
  }

  if (!session) {
    return (
      <section className="desk-card space-y-2" role="status" aria-live="polite">
        <h2 className="text-base font-medium text-ink">Recovering interview session…</h2>
        <p className="text-sm text-ink-soft">
          Reading saved checkpoint and turns from the local API.
        </p>
      </section>
    );
  }

  return (
    <ActiveStage
      session={session}
      machine={machine}
      currentQuestion={currentQuestion}
      elapsedS={elapsedS}
      remainingS={remainingS}
      waveform={media.waveform}
      micSpeaking={media.micSpeaking}
      micCalibrating={media.micCalibrating}
      pushToTalk={pushToTalk}
      pttHolding={pttHolding}
      onTogglePushToTalk={(enabled) => {
        setPttHolding(false);
        setPushToTalk(enabled);
      }}
      onPttStart={() => setPttHolding(true)}
      onPttEnd={() => {
        setPttHolding(false);
        void handleFinishSpokenAnswer();
      }}
      onFinishSpokenAnswer={() => void handleFinishSpokenAnswer()}
      onDiscardSpokenAnswer={() => void handleDiscardSpokenAnswer()}
      onSubmitTypedAnswer={(text) => void handleSubmitTypedAnswer(text)}
      onSwitchInputMode={(mode) => void handleSwitchInputMode(mode)}
      onReplayQuestion={handleReplayQuestion}
      onSkipSpeaking={handleBargeIn}
      onPause={() => void handlePause()}
      onResume={() => void handleResume()}
      onFinishSession={() => void handleFinishSession()}
      onCorrectTurn={handleCorrectTurn}
      localVoices={media.localVoices}
      selectedVoiceURI={media.selectedVoiceURI}
      onSelectVoiceURI={media.setSelectedVoiceURI}
      speechRate={media.speechRate}
      onChangeSpeechRate={media.setSpeechRate}
      cameraEnabled={media.cameraEnabled}
      cameraError={media.cameraError}
      cameraVideoRef={media.cameraVideoRef}
      onToggleCamera={(enabled) => void media.handleToggleCamera(enabled)}
      audioGapNotice={audioGapNotice}
      onDismissAudioGapNotice={() => setAudioGapNotice(null)}
      actionBusy={actionBusy}
    />
  );
}
