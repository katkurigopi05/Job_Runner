"use client";

import { useState, type RefObject } from "react";
import { LiveCoachingStrip } from "@/components/interview-live/coaching-strip";
import { TranscriptPanel } from "@/components/interview-live/transcript-panel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  INTERVIEWER_SOURCE_LABELS,
  INTERVIEW_TYPE_LABELS,
  PHASE_LABELS,
  estimatedQuestionCount,
  formatClock,
  isInterviewerTurn,
  type InterviewerTurn,
  type SessionView,
} from "@/lib/interview-live";
import type { InterviewMachineState } from "@/lib/interview-live-machine";
import type { LocalVoiceOption } from "@/lib/interview-live-tts";

export interface ActiveStageProps {
  session: SessionView;
  machine: InterviewMachineState;
  currentQuestion: InterviewerTurn | null;
  elapsedS: number;
  remainingS: number;
  waveform: number[];
  micSpeaking: boolean;
  micCalibrating: boolean;
  pushToTalk: boolean;
  pttHolding: boolean;
  onTogglePushToTalk: (enabled: boolean) => void;
  onPttStart: () => void;
  onPttEnd: () => void;
  onFinishSpokenAnswer: () => void;
  onDiscardSpokenAnswer: () => void;
  onSubmitTypedAnswer: (text: string) => void;
  onSwitchInputMode: (mode: "voice" | "typed") => void;
  onReplayQuestion: () => void;
  onSkipSpeaking: () => void;
  onPause: () => void;
  onResume: () => void;
  onFinishSession: () => void;
  onCorrectTurn: (seq: number, text: string) => Promise<void>;
  localVoices: LocalVoiceOption[];
  selectedVoiceURI: string;
  onSelectVoiceURI: (uri: string) => void;
  speechRate: number;
  onChangeSpeechRate: (rate: number) => void;
  cameraEnabled: boolean;
  cameraError: string | null;
  cameraVideoRef: RefObject<HTMLVideoElement | null>;
  onToggleCamera: (enabled: boolean) => void;
  audioGapNotice?: string | null;
  onDismissAudioGapNotice?: () => void;
  actionBusy: boolean;
}

function phaseBadgeVariant(
  phase: InterviewMachineState["phase"],
): "go" | "attn" | "stop" | "wait" | "default" {
  switch (phase) {
    case "LISTENING":
      return "go";
    case "SPEAKING":
    case "TRANSCRIBING":
    case "THINKING":
    case "RECOVERING":
      return "attn";
    case "PAUSED":
      return "wait";
    default:
      return "default";
  }
}

function connectionBadgeVariant(
  connection: InterviewMachineState["connection"],
): "go" | "attn" | "stop" {
  if (connection === "online") return "go";
  if (connection === "retrying") return "attn";
  return "stop";
}

function connectionLabel(connection: InterviewMachineState["connection"]): string {
  if (connection === "online") return "Online";
  if (connection === "retrying") return "Reconnecting…";
  return "Offline — retrying failed";
}

function splitPartialTranscript(text: string, stableText: string): {
  stable: string;
  tentative: string;
} {
  if (!text) return { stable: "", tentative: "" };
  if (!stableText) return { stable: "", tentative: text };
  if (text.startsWith(stableText)) {
    return { stable: stableText, tentative: text.slice(stableText.length) };
  }
  return { stable: stableText, tentative: text };
}

export function ActiveStage({
  session,
  machine,
  currentQuestion,
  elapsedS,
  remainingS,
  waveform,
  micSpeaking,
  micCalibrating,
  pushToTalk,
  pttHolding,
  onTogglePushToTalk,
  onPttStart,
  onPttEnd,
  onFinishSpokenAnswer,
  onDiscardSpokenAnswer,
  onSubmitTypedAnswer,
  onSwitchInputMode,
  onReplayQuestion,
  onSkipSpeaking,
  onPause,
  onResume,
  onFinishSession,
  onCorrectTurn,
  localVoices,
  selectedVoiceURI,
  onSelectVoiceURI,
  speechRate,
  onChangeSpeechRate,
  cameraEnabled,
  cameraError,
  cameraVideoRef,
  onToggleCamera,
  audioGapNotice,
  onDismissAudioGapNotice,
  actionBusy,
}: ActiveStageProps) {
  const [typedDraft, setTypedDraft] = useState("");
  const [voiceSettingsOpen, setVoiceSettingsOpen] = useState(false);

  const interviewerTurns = session.turns.filter(isInterviewerTurn);
  const mainQuestionsAsked = interviewerTurns.filter((t) => t.kind === "question").length;
  const estTotal = Math.max(mainQuestionsAsked, estimatedQuestionCount(session.config.duration_minutes));
  const questionProgress =
    mainQuestionsAsked > 0 ? `Question ${mainQuestionsAsked} of ~${estTotal}` : `0 of ~${estTotal}`;

  const isPaused = machine.phase === "PAUSED";
  const isRecovering = machine.phase === "RECOVERING";
  const isSpeaking = machine.phase === "SPEAKING";
  const isListening = machine.phase === "LISTENING";
  const isTranscribing = machine.phase === "TRANSCRIBING";
  const isThinking = machine.phase === "THINKING";

  const { stable: stablePartial, tentative: tentativePartial } = splitPartialTranscript(
    machine.partial?.text ?? "",
    machine.partial?.stableText ?? "",
  );

  function handleTypedSubmit(event: React.FormEvent) {
    event.preventDefault();
    const trimmed = typedDraft.trim();
    if (!trimmed || !isListening || actionBusy) return;
    setTypedDraft("");
    onSubmitTypedAnswer(trimmed);
  }

  let micStatusText = "Microphone idle";
  if (isPaused) {
    micStatusText = "Paused — microphone muted";
  } else if (isSpeaking) {
    micStatusText = "Half duplex — capture muted while interviewer speaks (speak to interrupt)";
  } else if (isTranscribing) {
    micStatusText = "Transcribing your answer on this machine…";
  } else if (isThinking) {
    micStatusText = "Preparing the next question…";
  } else if (isListening) {
    if (machine.audioClosedForOpenAnswer) {
      micStatusText = "Audio stream closed for this answer — finish or retake to continue";
    } else if (pushToTalk) {
      micStatusText = pttHolding
        ? "Push-to-talk active — recording"
        : "Push-to-talk ready — hold Space or button to speak";
    } else if (micCalibrating) {
      micStatusText = "Calibrating room noise floor…";
    } else if (micSpeaking) {
      micStatusText = "Listening — speech detected";
    } else {
      micStatusText = "Listening — auto-ends after 1.2s of silence";
    }
  }

  return (
    <div className="space-y-6">
      <section className="desk-card space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={phaseBadgeVariant(machine.phase)} role="status" aria-live="polite">
              <span
                aria-hidden="true"
                className={`status-dot ${
                  isListening ? "bg-go" : isPaused ? "bg-wait" : "bg-attn"
                }`}
              />
              {PHASE_LABELS[machine.phase]}
            </Badge>
            <Badge variant={connectionBadgeVariant(machine.connection)} role="status">
              {connectionLabel(machine.connection)}
            </Badge>
            <span className="text-xs text-ink-soft">
              {INTERVIEW_TYPE_LABELS[session.config.interview_type]} ·{" "}
              <span className="font-mono text-ink">{questionProgress}</span>
            </span>
            {session.config.remote_ai && session.config.application_id ? (
              <Badge variant="default">Posting questions · answers stay local</Badge>
            ) : (
              <Badge variant="default">Local only</Badge>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-4 font-mono text-xs text-ink-soft tabular-nums">
            <span>
              Elapsed <strong className="text-ink">{formatClock(elapsedS)}</strong>
            </span>
            <span>
              Remaining{" "}
              <strong className={remainingS <= 90 ? "text-attn-text" : "text-ink"}>
                {formatClock(remainingS)}
              </strong>
            </span>
          </div>
        </div>

        {isRecovering ? (
          <div role="status" aria-live="polite" className="aside aside-attn py-1 text-sm text-ink">
            Recovering session state from checkpoint…
          </div>
        ) : null}

        {machine.error ? (
          <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
            {machine.error}
          </p>
        ) : null}

        {audioGapNotice ? (
          <div
            role="alert"
            className="aside aside-attn flex flex-wrap items-center justify-between gap-2 py-1 text-sm"
          >
            <span className="text-ink">{audioGapNotice}</span>
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="secondary" size="sm" onClick={() => onSwitchInputMode("typed")}>
                Type instead
              </Button>
              {onDismissAudioGapNotice ? (
                <Button variant="ghost" size="sm" onClick={onDismissAudioGapNotice}>
                  Dismiss
                </Button>
              ) : null}
            </div>
          </div>
        ) : null}

        <div className="space-y-3 border-t border-rule pt-4" aria-live="polite">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 text-xs text-ink-faint">
              <span className="font-medium text-ink">Interviewer</span>
              {currentQuestion ? (
                <>
                  <Badge variant={currentQuestion.kind === "closing" ? "attn" : "default"}>
                    {currentQuestion.kind === "followup"
                      ? "Follow-up"
                      : currentQuestion.kind === "closing"
                        ? "Closing"
                        : "Question"}
                  </Badge>
                  {currentQuestion.source === "posting" ? (
                    <Badge variant="attn">{INTERVIEWER_SOURCE_LABELS.posting}</Badge>
                  ) : null}
                  <span className="font-mono">
                    {currentQuestion.topic} · {currentQuestion.difficulty}
                    {currentQuestion.source !== "posting"
                      ? ` · ${INTERVIEWER_SOURCE_LABELS[currentQuestion.source] ?? currentQuestion.source}`
                      : ""}
                  </span>
                </>
              ) : null}
              {isSpeaking ? (
                <span className="inline-flex items-center gap-1.5 font-medium text-attn-text">
                  <span aria-hidden="true" className="status-dot animate-pulse bg-attn" />
                  Speaking aloud
                </span>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {isSpeaking ? (
                <Button variant="secondary" size="sm" onClick={onSkipSpeaking}>
                  Start answering now
                </Button>
              ) : null}
              <Button
                variant="secondary"
                size="sm"
                disabled={!currentQuestion || localVoices.length === 0 || isPaused || isRecovering || isThinking}
                onClick={onReplayQuestion}
              >
                Replay question
              </Button>
              <Button
                variant="ghost"
                size="sm"
                aria-expanded={voiceSettingsOpen}
                onClick={() => setVoiceSettingsOpen((open) => !open)}
              >
                Voice settings
              </Button>
            </div>
          </div>

          <p className="quoted text-ink">
            {currentQuestion
              ? currentQuestion.text
              : isRecovering
                ? "Restoring your place in the interview…"
                : "Preparing the next question…"}
          </p>

          {localVoices.length === 0 ? (
            <p className="text-xs text-ink-faint">
              Text-only mode: no local system voices are available in this browser.
            </p>
          ) : null}

          {voiceSettingsOpen ? (
            <div className="grid gap-3 border-t border-rule pt-3 sm:grid-cols-2">
              <label className="block text-xs text-ink-soft">
                Local voice
                <select
                  className="mt-1 w-full rounded-lg border border-rule bg-paper px-2.5 py-1.5 text-xs text-ink"
                  value={selectedVoiceURI}
                  disabled={localVoices.length === 0}
                  onChange={(e) => onSelectVoiceURI(e.target.value)}
                >
                  {localVoices.length === 0 ? (
                    <option value="">No local voices</option>
                  ) : (
                    localVoices.map((v) => (
                      <option key={v.voiceURI} value={v.voiceURI}>
                        {v.name} ({v.lang})
                      </option>
                    ))
                  )}
                </select>
              </label>
              <label className="block text-xs text-ink-soft">
                Speech rate <span className="font-mono text-ink">{speechRate.toFixed(2)}x</span>
                <input
                  type="range"
                  min={0.75}
                  max={1.5}
                  step={0.05}
                  value={speechRate}
                  disabled={localVoices.length === 0}
                  onChange={(e) => onChangeSpeechRate(Number(e.target.value))}
                  className="mt-2 block w-full accent-brand"
                />
              </label>
            </div>
          ) : null}
        </div>
      </section>

      <section className="desk-card space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Answer input mode">
            <Button
              variant={machine.inputMode === "voice" ? "default" : "secondary"}
              size="sm"
              disabled={machine.micDenied}
              aria-pressed={machine.inputMode === "voice"}
              onClick={() => onSwitchInputMode("voice")}
            >
              Voice answer
            </Button>
            <Button
              variant={machine.inputMode === "typed" ? "default" : "secondary"}
              size="sm"
              aria-pressed={machine.inputMode === "typed"}
              onClick={() => onSwitchInputMode("typed")}
            >
              Type instead
            </Button>
            {machine.inputMode === "voice" && !machine.micDenied ? (
              <Button
                variant={pushToTalk ? "accent" : "outline"}
                size="sm"
                aria-pressed={pushToTalk}
                onClick={() => onTogglePushToTalk(!pushToTalk)}
              >
                Push-to-talk: {pushToTalk ? "On" : "Off"}
              </Button>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {isPaused ? (
              <Button variant="default" size="sm" disabled={actionBusy} onClick={onResume}>
                Resume interview
              </Button>
            ) : (
              <Button
                variant="secondary"
                size="sm"
                disabled={actionBusy || isRecovering}
                onClick={onPause}
              >
                Pause
              </Button>
            )}
            <Button
              variant="danger"
              size="sm"
              disabled={actionBusy || isRecovering}
              onClick={onFinishSession}
            >
              End interview
            </Button>
          </div>
        </div>

        {machine.micDenied ? (
          <div role="alert" className="aside aside-attn flex flex-wrap items-center justify-between gap-2 py-1 text-sm">
            <span className="text-ink">
              Microphone permission was denied. You can continue the interview by typing your
              answers.
            </span>
            <Button
              variant="default"
              size="sm"
              onClick={() => onSwitchInputMode("typed")}
            >
              Type instead
            </Button>
          </div>
        ) : null}

        {machine.inputMode === "voice" ? (
          <div className="space-y-4 border-t border-rule pt-4">
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="text-ink-soft" role="status" aria-live="polite">
                  {micStatusText}
                </span>
                {machine.bargedIn ? (
                  <span className="font-mono text-attn-text">Barge-in detected</span>
                ) : null}
              </div>

              <div
                role="img"
                aria-label={`Microphone waveform: ${micStatusText}`}
                className="flex h-12 items-end gap-1 rounded-lg bg-paper px-3 py-2"
              >
                {waveform.map((level, index) => {
                  const pct = Math.max(8, Math.min(100, Math.round(level * 340)));
                  return (
                    <span
                      key={index}
                      className={`flex-1 rounded-sm ${
                        isListening && !isPaused
                          ? micSpeaking || pttHolding
                            ? "bg-go"
                            : "bg-brand/70"
                          : "bg-paper-high"
                      }`}
                      style={{ height: `${pct}%` }}
                    />
                  );
                })}
              </div>

              <div className="flex flex-wrap items-center gap-2 pt-1">
                {pushToTalk ? (
                  <Button
                    variant={pttHolding ? "accent" : "default"}
                    disabled={!isListening || isPaused || actionBusy}
                    onPointerDown={(e) => {
                      e.preventDefault();
                      onPttStart();
                    }}
                    onPointerUp={() => {
                      if (pttHolding) onPttEnd();
                    }}
                    onPointerCancel={() => {
                      if (pttHolding) onPttEnd();
                    }}
                    onPointerLeave={() => {
                      if (pttHolding) onPttEnd();
                    }}
                  >
                    {pttHolding ? "Release to send answer" : "Hold to speak (Space)"}
                  </Button>
                ) : (
                  <Button
                    variant="default"
                    disabled={!isListening || isPaused || actionBusy}
                    onClick={onFinishSpokenAnswer}
                  >
                    Finish answer
                  </Button>
                )}

                <Button
                  variant="secondary"
                  disabled={
                    !isListening ||
                    isPaused ||
                    actionBusy ||
                    (!machine.audioSentForOpenAnswer && !machine.audioClosedForOpenAnswer)
                  }
                  onClick={onDiscardSpokenAnswer}
                >
                  Retake answer
                </Button>
              </div>
            </div>

            <div className="space-y-1.5 border-t border-rule pt-3">
              <LiveCoachingStrip live={machine.partial?.live ?? null} active={isListening && !isPaused} />
              <div className="flex items-center justify-between gap-2 text-xs text-ink-faint">
                <span>Live transcript (local faster-whisper)</span>
                {machine.partial ? (
                  <span className="font-mono">
                    {machine.partial.audioS.toFixed(1)}s · chunk #{machine.partial.seq}
                  </span>
                ) : null}
              </div>
              <div
                aria-live="polite"
                aria-label="Live transcript"
                className="min-h-20 rounded-lg bg-paper p-3 text-sm leading-relaxed"
              >
                {stablePartial || tentativePartial ? (
                  <p className="whitespace-pre-wrap">
                    {stablePartial ? (
                      <span data-testid="transcript-stable" className="text-ink">
                        {stablePartial}
                      </span>
                    ) : null}
                    {tentativePartial ? (
                      <span
                        data-testid="transcript-tentative"
                        className="italic text-ink-faint"
                      >
                        {tentativePartial}
                      </span>
                    ) : null}
                  </p>
                ) : (
                  <p className="text-ink-faint">
                    {isListening
                      ? "Your words will appear here as you speak…"
                      : isTranscribing
                        ? "Finalizing transcript on this machine…"
                        : "Waiting for the current question to finish."}
                  </p>
                )}
              </div>
            </div>
          </div>
        ) : (
          <form onSubmit={handleTypedSubmit} className="space-y-3 border-t border-rule pt-4">
            <label htmlFor="typed-answer-input" className="block text-sm text-ink">
              Type your answer
              <textarea
                id="typed-answer-input"
                rows={4}
                disabled={!isListening || isPaused || actionBusy}
                value={typedDraft}
                onChange={(e) => setTypedDraft(e.target.value)}
                onKeyDown={(e) => {
                  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                    e.preventDefault();
                    const trimmed = typedDraft.trim();
                    if (trimmed && isListening && !actionBusy) {
                      setTypedDraft("");
                      onSubmitTypedAnswer(trimmed);
                    }
                  }
                }}
                placeholder={
                  isPaused
                    ? "Resume the session to answer…"
                    : isSpeaking
                      ? "Wait for the question or click 'Start answering now'…"
                      : "Write your answer here…"
                }
                className="mt-1.5 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45 disabled:opacity-60"
              />
            </label>
            <div className="flex flex-wrap items-center gap-3">
              <Button
                type="submit"
                variant="default"
                disabled={!isListening || isPaused || actionBusy || !typedDraft.trim()}
              >
                {isTranscribing ? "Submitting…" : "Submit answer"}
              </Button>
              <span className="text-xs text-ink-faint">
                Or press <kbd className="rounded bg-paper-high px-1.5 py-0.5">Ctrl+Enter</kbd> to
                submit.
              </span>
            </div>
          </form>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-rule pt-3 text-xs text-ink-faint">
          <label className="inline-flex items-center gap-2 text-ink-soft">
            <input
              type="checkbox"
              checked={cameraEnabled}
              onChange={(e) => onToggleCamera(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-rule accent-brand"
            />
            Local camera preview (never uploaded or analysed)
          </label>
          <span>
            <kbd className="rounded bg-paper-high px-1.5 py-0.5 text-ink-soft">Esc</kbd> pause /
            resume
            {pushToTalk ? (
              <>
                {" · "}
                <kbd className="rounded bg-paper-high px-1.5 py-0.5 text-ink-soft">Space</kbd>{" "}
                hold to talk
              </>
            ) : null}
          </span>
        </div>

        {cameraError ? (
          <p role="alert" className="text-xs text-stop">
            {cameraError}
          </p>
        ) : null}
        {cameraEnabled ? (
          <video
            ref={cameraVideoRef}
            muted
            playsInline
            aria-label="Local camera preview"
            className="max-h-44 w-full max-w-xs rounded-lg border border-rule bg-side object-cover"
          />
        ) : null}
      </section>

      <TranscriptPanel
        turns={session.turns}
        showNotes={session.config.feedback !== "off"}
        onCorrectTurn={onCorrectTurn}
      />
    </div>
  );
}
