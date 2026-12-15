"use client";

import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { ActiveStage } from "@/components/interview-live/active-stage";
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
  fetchReadiness,
  fetchSession,
  fetchSessionReport,
  fetchSetupOptions,
  finalizeAnswer,
  requestNextQuestion,
  runSessionAction,
  uploadAudioChunkWithRetry,
  type CandidateTurn,
  type InterviewerTurn,
  type Readiness,
  type SessionCreate,
  type SessionReport,
  type SessionView,
  type SetupApplicationOption,
  type SetupResumeOption,
} from "@/lib/interview-live";
import { isPermissionDeniedError } from "@/lib/interview-live-audio";
import {
  initialMachineState,
  interviewMachineReducer,
  shouldCaptureAudio,
  type InterviewMachineState,
} from "@/lib/interview-live-machine";

export function LiveInterviewWorkspace() {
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

  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [readinessLoading, setReadinessLoading] = useState<boolean>(true);
  const [readinessError, setReadinessError] = useState<string | null>(null);
  const [applications, setApplications] = useState<SetupApplicationOption[]>([]);
  const [resumes, setResumes] = useState<SetupResumeOption[]>([]);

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

  const runTokenRef = useRef<number>(0);
  const loadedSessionIdRef = useRef<string | null>(null);
  const chunkSeqRef = useRef<number>(0);
  const uploadChainRef = useRef<Promise<void>>(Promise.resolve());
  const uploadAbortRef = useRef<AbortController | null>(null);
  const activeAnswerIdRef = useRef<string | null>(null);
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
    let active = true;
    setReadinessLoading(true);
    void fetchReadiness()
      .then((data) => {
        if (!active) return;
        setReadiness(data);
        setReadinessError(null);
      })
      .catch((err) => {
        if (!active) return;
        setReadinessError(
          err instanceof Error ? err.message : "Could not load interview readiness.",
        );
      })
      .finally(() => {
        if (active) setReadinessLoading(false);
      });

    void fetchSetupOptions().then((opts) => {
      if (!active) return;
      setApplications(opts.applications);
      setResumes(opts.resumes);
    });

    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    const tokenRef = runTokenRef;
    const activeAudioRef = audioRef;
    return () => {
      tokenRef.current += 1;
      cancelActiveSpeech();
      uploadAbortRef.current?.abort();
      void activeAudioRef.current?.stop();
      stopCamera();
    };
  }, [audioRef, cancelActiveSpeech, stopCamera]);

  const handleSessionCompletedFromApi = useCallback(
    async (sessionId: string, token: number) => {
      cancelActiveSpeech();
      uploadAbortRef.current?.abort();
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

  const enqueueAudioChunk = useCallback(
    (pcm: Uint8Array) => {
      const current = machineRef.current;
      if (!shouldCaptureAudio(current)) return;
      const sessionId = current.sessionId;
      const answerId = current.openAnswerId;
      if (!sessionId || !answerId || activeAnswerIdRef.current !== answerId) return;

      const seq = chunkSeqRef.current;
      chunkSeqRef.current += 1;
      const signal = uploadAbortRef.current?.signal;
      const token = runTokenRef.current;

      uploadChainRef.current = uploadChainRef.current
        .catch(() => undefined)
        .then(async () => {
          if (runTokenRef.current !== token || signal?.aborted) return;
          if (activeAnswerIdRef.current !== answerId) return;
          try {
            const partial = await uploadAudioChunkWithRetry(sessionId, answerId, seq, pcm, {
              maxRetries: 3,
              baseDelayMs: 300,
              signal,
              onAttemptFailed: (attempt) => {
                if (runTokenRef.current !== token) return;
                dispatch({
                  type: "CONNECTION_STATUS",
                  status: attempt >= 4 ? "offline" : "retrying",
                });
              },
              onRecovered: () => {
                if (runTokenRef.current !== token) return;
                dispatch({ type: "CONNECTION_STATUS", status: "online" });
              },
            });
            if (runTokenRef.current !== token || activeAnswerIdRef.current !== answerId) return;
            markAudioSent(sessionId, answerId);
            dispatch({
              type: "AUDIO_CHUNK_ACK",
              partial: {
                answerId: partial.answer_id,
                seq: partial.seq,
                text: partial.text,
                stableText: partial.stable_text,
                audioS: partial.audio_s,
              },
            });
          } catch (err) {
            if (err instanceof DOMException && err.name === "AbortError") return;
            if (runTokenRef.current !== token) return;
            if (err instanceof InterviewLiveApiError && err.code === "invalid_state") {
              void handleSessionCompletedFromApi(sessionId, token);
              return;
            }
            dispatch({ type: "CONNECTION_STATUS", status: "offline" });
          }
        });
    },
    [handleSessionCompletedFromApi],
  );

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
    uploadAbortRef.current?.abort();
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
        await controller.flush();
        controller.setMode("idle");
      }
      await uploadChainRef.current.catch(() => undefined);
      if (runTokenRef.current !== token) return;

      const candidateTurn: CandidateTurn = await finalizeAnswer(sessionId, answerId, {
        question_seq: questionSeq,
        text: null,
      });
      if (runTokenRef.current !== token) return;
      clearAudioSentFlag(sessionId, answerId);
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
    if (nextId !== activeAnswerIdRef.current) {
      uploadAbortRef.current?.abort();
      activeAnswerIdRef.current = nextId;
      chunkSeqRef.current = 0;
      uploadChainRef.current = Promise.resolve();
      uploadAbortRef.current = nextId ? new AbortController() : null;
    }
  }, [machine.openAnswerId]);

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
    uploadAbortRef.current?.abort();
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
    audioRef.current?.setMode("idle");
    dispatch({ type: "PAUSE" });
    try {
      const paused = await runSessionAction(current.sessionId, "pause");
      if (runTokenRef.current !== token) return;
      setSession(paused);
      setElapsedS(paused.elapsed_s);
      setRemainingS(paused.remaining_s);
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
    uploadAbortRef.current?.abort();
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
        readinessLoading={readinessLoading}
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
        loading={reportLoading}
        error={reportError}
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
      actionBusy={actionBusy}
    />
  );
}
