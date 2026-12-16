"use client";

import Link from "next/link";
import { useState, type RefObject } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DIFFICULTY_LABELS,
  DURATION_PRESETS,
  FEEDBACK_LABELS,
  INTERVIEW_TYPES,
  INTERVIEW_TYPE_LABELS,
  INTERVIEWER_LABELS,
  MAX_DURATION_MINUTES,
  MIN_DURATION_MINUTES,
  MODE_LABELS,
  disclosureSendsForSetup,
  type Difficulty,
  type FeedbackMode,
  type InterviewType,
  type Interviewer,
  type Mode,
  type Readiness,
  type SessionCreate,
  type SetupApplicationOption,
  type SetupResumeOption,
} from "@/lib/interview-live";
import type { AudioDeviceOption } from "@/lib/interview-live-audio";
import type { LocalVoiceOption } from "@/lib/interview-live-tts";

const fieldClass =
  "mt-1 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45";

export interface SetupPanelProps {
  readiness: Readiness | null;
  readinessLoading: boolean;
  readinessError: string | null;
  applications: SetupApplicationOption[];
  resumes: SetupResumeOption[];
  initialApplicationId: string;
  initialPlanId: string;
  initialResumeId: string;
  localVoices: LocalVoiceOption[];
  selectedVoiceURI: string;
  onSelectVoiceURI: (uri: string) => void;
  speechRate: number;
  onChangeSpeechRate: (rate: number) => void;
  devices: AudioDeviceOption[];
  selectedDeviceId: string;
  onSelectDeviceId: (deviceId: string) => void;
  micTestActive: boolean;
  micTestLevel: number;
  micTestSpeaking: boolean;
  micError: string | null;
  onToggleMicTest: () => void;
  cameraEnabled: boolean;
  cameraError: string | null;
  cameraVideoRef: RefObject<HTMLVideoElement | null>;
  onToggleCamera: (enabled: boolean) => void;
  starting: boolean;
  error: string | null;
  onStart: (payload: SessionCreate) => void;
}

export function SetupPanel({
  readiness,
  readinessLoading,
  readinessError,
  applications,
  resumes,
  initialApplicationId,
  initialPlanId,
  initialResumeId,
  localVoices,
  selectedVoiceURI,
  onSelectVoiceURI,
  speechRate,
  onChangeSpeechRate,
  devices,
  selectedDeviceId,
  onSelectDeviceId,
  micTestActive,
  micTestLevel,
  micTestSpeaking,
  micError,
  onToggleMicTest,
  cameraEnabled,
  cameraError,
  cameraVideoRef,
  onToggleCamera,
  starting,
  error,
  onStart,
}: SetupPanelProps) {
  const [interviewType, setInterviewType] = useState<InterviewType>("behavioral");
  const [difficulty, setDifficulty] = useState<Difficulty>("adaptive");
  const [durationMinutes, setDurationMinutes] = useState<number>(30);
  const [durationInput, setDurationInput] = useState<string>("30");
  const [interviewer, setInterviewer] = useState<Interviewer>("neutral");
  const [mode, setMode] = useState<Mode>("mock");
  const [feedback, setFeedback] = useState<FeedbackMode>("minimal");
  const [applicationId, setApplicationId] = useState<string>(initialApplicationId);
  const [resumeId, setResumeId] = useState<string>(initialResumeId);
  const [disclosureOpen, setDisclosureOpen] = useState<boolean>(false);
  const [disclosureRead, setDisclosureRead] = useState<boolean>(false);
  const [remoteAi, setRemoteAi] = useState<boolean>(false);
  const [validationError, setValidationError] = useState<string | null>(null);

  const micPercent = Math.min(100, Math.round(micTestLevel * 300));
  const remoteAvailable = Boolean(readiness?.remote_available);
  const remoteCheckboxDisabled = !remoteAvailable || !disclosureRead;
  const disclosureSends = readiness
    ? disclosureSendsForSetup(readiness.disclosure, {
        applicationSelected: Boolean(applicationId),
        remoteAi,
      })
    : [];

  function choosePreset(minutes: number) {
    setDurationMinutes(minutes);
    setDurationInput(String(minutes));
    setValidationError(null);
  }

  function handleCustomDurationChange(raw: string) {
    setDurationInput(raw);
    const parsed = Number.parseInt(raw, 10);
    if (Number.isFinite(parsed)) {
      setDurationMinutes(parsed);
    }
    setValidationError(null);
  }

  function handleToggleDisclosure() {
    const next = !disclosureOpen;
    setDisclosureOpen(next);
    if (next) {
      setDisclosureRead(true);
    }
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    const parsed = Number.parseInt(durationInput, 10);
    if (
      !Number.isInteger(parsed) ||
      parsed < MIN_DURATION_MINUTES ||
      parsed > MAX_DURATION_MINUTES
    ) {
      setValidationError(
        `Duration must be a whole number between ${MIN_DURATION_MINUTES} and ${MAX_DURATION_MINUTES} minutes.`,
      );
      return;
    }
    setValidationError(null);
    onStart({
      interview_type: interviewType,
      difficulty,
      duration_minutes: parsed,
      interviewer,
      mode,
      feedback,
      application_id: applicationId || null,
      plan_id: initialPlanId || null,
      resume_id: resumeId || null,
      remote_ai: remoteCheckboxDisabled ? false : remoteAi,
    });
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-6" noValidate>
      <section className="desk-card space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-base font-medium text-ink">Session setup</h2>
            <p className="mt-1 text-sm text-ink-soft">
              Choose the interview format, pace, and optional context. Everything stays on this
              machine unless you explicitly turn remote AI on below.
            </p>
          </div>
          <Link
            href="/interview/history"
            className="inline-flex items-center rounded-xl border border-rule bg-paper px-3 py-1.5 text-xs font-medium text-ink-soft hover:border-ink-faint hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45"
          >
            Past sessions
          </Link>
        </div>

        <div className="grid gap-4 md:grid-cols-3">
          <label className="block text-sm text-ink">
            Interview type
            <select
              className={fieldClass}
              value={interviewType}
              onChange={(e) => setInterviewType(e.target.value as InterviewType)}
            >
              {INTERVIEW_TYPES.map((type) => (
                <option key={type} value={type}>
                  {INTERVIEW_TYPE_LABELS[type]}
                </option>
              ))}
            </select>
          </label>

          <label className="block text-sm text-ink">
            Difficulty
            <select
              className={fieldClass}
              value={difficulty}
              onChange={(e) => setDifficulty(e.target.value as Difficulty)}
            >
              {(Object.keys(DIFFICULTY_LABELS) as Difficulty[]).map((level) => (
                <option key={level} value={level}>
                  {DIFFICULTY_LABELS[level]}
                </option>
              ))}
            </select>
          </label>

          <label className="block text-sm text-ink">
            Interviewer style
            <select
              className={fieldClass}
              value={interviewer}
              onChange={(e) => setInterviewer(e.target.value as Interviewer)}
            >
              {(Object.keys(INTERVIEWER_LABELS) as Interviewer[]).map((style) => (
                <option key={style} value={style}>
                  {INTERVIEWER_LABELS[style].label} — {INTERVIEWER_LABELS[style].detail}
                </option>
              ))}
            </select>
          </label>
        </div>

        {interviewType === "salary_negotiation" ? (
          <p className="aside text-xs text-ink-soft">
            Salary negotiation is a conversation practice mode only. It never reads or states your
            saved salary data.
          </p>
        ) : null}

        <div className="grid gap-4 md:grid-cols-3">
          <fieldset className="space-y-2">
            <legend className="text-sm text-ink">Duration (minutes)</legend>
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Duration presets">
              {DURATION_PRESETS.map((preset) => (
                <button
                  key={preset}
                  type="button"
                  aria-pressed={durationMinutes === preset}
                  onClick={() => choosePreset(preset)}
                  className={`rounded-lg border px-2.5 py-1.5 font-mono text-xs transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/45 ${
                    durationMinutes === preset
                      ? "border-brand bg-brand-soft text-ink"
                      : "border-rule bg-paper text-ink-soft hover:border-ink-faint hover:text-ink"
                  }`}
                >
                  {preset}m
                </button>
              ))}
            </div>
            <label className="block text-xs text-ink-soft">
              Custom minutes ({MIN_DURATION_MINUTES}–{MAX_DURATION_MINUTES})
              <input
                type="number"
                min={MIN_DURATION_MINUTES}
                max={MAX_DURATION_MINUTES}
                step={1}
                value={durationInput}
                onChange={(e) => handleCustomDurationChange(e.target.value)}
                className={`${fieldClass} font-mono`}
              />
            </label>
          </fieldset>

          <label className="block text-sm text-ink">
            Mode
            <select
              className={fieldClass}
              value={mode}
              onChange={(e) => setMode(e.target.value as Mode)}
            >
              {(Object.keys(MODE_LABELS) as Mode[]).map((item) => (
                <option key={item} value={item}>
                  {MODE_LABELS[item].label} — {MODE_LABELS[item].detail}
                </option>
              ))}
            </select>
          </label>

          <label className="block text-sm text-ink">
            Feedback level
            <select
              className={fieldClass}
              value={feedback}
              onChange={(e) => setFeedback(e.target.value as FeedbackMode)}
            >
              {(Object.keys(FEEDBACK_LABELS) as FeedbackMode[]).map((item) => (
                <option key={item} value={item}>
                  {FEEDBACK_LABELS[item]}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="grid gap-4 border-t border-rule pt-4 md:grid-cols-2">
          <label className="block text-sm text-ink">
            Application (optional)
            <select
              className={fieldClass}
              value={applicationId}
              onChange={(e) => {
                const next = e.target.value;
                setApplicationId(next);
                if (next && remoteAi) {
                  setDisclosureOpen(true);
                }
              }}
            >
              <option value="">Standalone practice</option>
              {applications.map((app) => (
                <option key={app.id} value={app.id}>
                  {app.label}
                </option>
              ))}
            </select>
          </label>

          <label className="block text-sm text-ink">
            Résumé for project prompts (optional)
            <select
              className={fieldClass}
              value={resumeId}
              onChange={(e) => setResumeId(e.target.value)}
            >
              <option value="">Default résumé</option>
              {resumes.map((res) => (
                <option key={res.id} value={res.id}>
                  {res.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        {initialPlanId ? (
          <p className="aside text-xs text-ink-soft">
            Linked prep plan: <span className="font-mono text-ink">{initialPlanId}</span>
          </p>
        ) : null}
      </section>

      <section className="desk-card space-y-5">
        <div>
          <h2 className="text-base font-medium text-ink">Voice, microphone & optional preview</h2>
          <p className="mt-1 text-sm text-ink-soft">
            Audio is captured with echo cancellation, noise suppression and auto-gain control and
            transcribed on this machine.
          </p>
        </div>

        <div className="grid gap-4 md:grid-cols-2">
          <div className="space-y-3">
            <label className="block text-sm text-ink">
              Microphone
              <select
                className={fieldClass}
                value={selectedDeviceId}
                onChange={(e) => onSelectDeviceId(e.target.value)}
              >
                <option value="">System default microphone</option>
                {devices.map((device) => (
                  <option key={device.deviceId} value={device.deviceId}>
                    {device.label}
                  </option>
                ))}
              </select>
            </label>

            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs text-ink-soft">
                  Input level:{" "}
                  <span className="font-mono text-ink">
                    {micTestActive
                      ? micTestSpeaking
                        ? `Speech detected (${micPercent}%)`
                        : `Listening (${micPercent}%)`
                      : "Not testing"}
                  </span>
                </span>
                <Button variant="secondary" size="sm" onClick={onToggleMicTest}>
                  {micTestActive ? "Stop mic test" : "Test microphone"}
                </Button>
              </div>
              <div
                role="meter"
                aria-label="Microphone input level"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={micTestActive ? micPercent : 0}
                className="h-2.5 w-full overflow-hidden rounded-full bg-paper-high"
              >
                <div
                  className={`h-full transition-[width] ${micTestSpeaking ? "bg-go" : "bg-brand"}`}
                  style={{ width: `${micTestActive ? micPercent : 0}%` }}
                />
              </div>
              {micError ? (
                <p role="alert" className="aside aside-stop text-xs text-stop">
                  {micError}
                </p>
              ) : null}
            </div>
          </div>

          <div className="space-y-3">
            <label className="block text-sm text-ink">
              Interviewer voice (local system voices only)
              <select
                className={fieldClass}
                value={selectedVoiceURI}
                disabled={localVoices.length === 0}
                onChange={(e) => onSelectVoiceURI(e.target.value)}
              >
                {localVoices.length === 0 ? (
                  <option value="">Text-only mode (no local voices available)</option>
                ) : (
                  localVoices.map((voice) => (
                    <option key={voice.voiceURI} value={voice.voiceURI}>
                      {voice.name} ({voice.lang})
                    </option>
                  ))
                )}
              </select>
            </label>

            {localVoices.length === 0 ? (
              <p role="status" className="aside aside-attn text-xs text-ink-soft">
                No local system voices were found in this browser. Questions will display as text
                only — remote speech voices are never used.
              </p>
            ) : null}

            <label className="block text-sm text-ink">
              Speaking rate{" "}
              <span className="font-mono text-xs text-ink-soft">{speechRate.toFixed(2)}x</span>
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
        </div>

        <div className="space-y-3 border-t border-rule pt-4">
          <label className="inline-flex items-center gap-2 text-sm text-ink">
            <input
              type="checkbox"
              checked={cameraEnabled}
              onChange={(e) => onToggleCamera(e.target.checked)}
              className="h-4 w-4 rounded border-rule accent-brand"
            />
            Show local camera preview (off by default)
          </label>
          <p className="text-xs text-ink-faint">
            Local browser preview only. Video stays inside this page and is never uploaded, stored,
            or analysed in Wave 1.
          </p>
          {cameraError ? (
            <p role="alert" className="aside aside-stop text-xs text-stop">
              {cameraError}
            </p>
          ) : null}
          {cameraEnabled ? (
            <video
              ref={cameraVideoRef}
              muted
              playsInline
              aria-label="Local camera preview"
              className="max-h-52 w-full max-w-md rounded-lg border border-rule bg-side object-cover"
            />
          ) : null}
        </div>
      </section>

      <section className="desk-card space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-medium text-ink">Local readiness & remote AI consent</h2>
            <p className="mt-1 text-sm text-ink-soft">
              Transcription and rule-based notes run locally by default. Remote AI is opt-in per
              session.
            </p>
          </div>
          {readinessLoading ? (
            <Badge variant="wait">Checking readiness…</Badge>
          ) : readiness ? (
            <Badge variant="go">Local engine ready</Badge>
          ) : (
            <Badge variant="stop">Readiness unavailable</Badge>
          )}
        </div>

        {readinessError ? (
          <p role="alert" className="aside aside-stop text-sm text-stop">
            {readinessError}
          </p>
        ) : null}

        {readiness ? (
          <dl className="grid gap-3 border-t border-rule pt-3 text-sm sm:grid-cols-3">
            <div>
              <dt className="text-xs text-ink-faint">Local Whisper</dt>
              <dd className="mt-0.5 font-mono text-xs text-ink">
                {readiness.whisper_model} · {readiness.whisper_loaded ? "loaded" : "ready on demand"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink-faint">ffmpeg</dt>
              <dd className="mt-0.5 font-mono text-xs text-ink">
                {readiness.ffmpeg ? "available" : "missing"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink-faint">Kaggle remote AI</dt>
              <dd className="mt-0.5 font-mono text-xs text-ink">
                {readiness.kaggle_state} · {readiness.remote_available ? "available" : "unavailable"}
              </dd>
            </div>
          </dl>
        ) : null}

        <div className="space-y-3 border-t border-rule pt-4">
          <div className="flex flex-wrap items-center gap-3">
            <Button
              variant="secondary"
              size="sm"
              aria-expanded={disclosureOpen}
              aria-controls="remote-ai-disclosure"
              onClick={handleToggleDisclosure}
              disabled={!readiness}
            >
              {disclosureOpen ? "Hide remote AI disclosure" : "Review remote AI disclosure"}
            </Button>
            {disclosureRead ? (
              <span className="text-xs text-go">Disclosure reviewed</span>
            ) : (
              <span className="text-xs text-ink-faint">
                Open the disclosure before enabling remote AI.
              </span>
            )}
          </div>

          {disclosureOpen && readiness ? (
            <div
              id="remote-ai-disclosure"
              className="aside aside-attn space-y-3 py-1 text-sm text-ink-soft"
            >
              <p className="text-xs font-medium text-ink">
                Remote AI disclosure (provider:{" "}
                <span className="font-mono">{readiness.disclosure.provider}</span>)
              </p>
              <div className="grid gap-3 md:grid-cols-2">
                <div>
                  <p className="text-xs font-medium text-ink">Sends</p>
                  <ul className="mt-1 list-disc space-y-1 pl-4 text-xs">
                    {disclosureSends.map((line, index) => (
                      <li key={index}>{line}</li>
                    ))}
                  </ul>
                </div>
                <div>
                  <p className="text-xs font-medium text-ink">Never sends</p>
                  <ul className="mt-1 list-disc space-y-1 pl-4 text-xs">
                    {readiness.disclosure.never_sends.map((line, index) => (
                      <li key={index}>{line}</li>
                    ))}
                  </ul>
                </div>
              </div>
            </div>
          ) : null}

          <label
            className={`flex items-start gap-2.5 text-sm ${
              remoteCheckboxDisabled ? "text-ink-faint" : "text-ink"
            }`}
          >
            <input
              type="checkbox"
              checked={remoteAi}
              disabled={remoteCheckboxDisabled}
              onChange={(e) => {
                const checked = e.target.checked;
                setRemoteAi(checked);
                if (checked && applicationId) {
                  setDisclosureOpen(true);
                }
              }}
              className="mt-0.5 h-4 w-4 rounded border-rule accent-brand disabled:opacity-50"
            />
            <span>
              Enable remote AI (Kaggle) for follow-ups and evaluation notes in this session
              {!remoteAvailable && readiness ? (
                <span className="block text-xs text-ink-faint">
                  Kaggle is currently {readiness.kaggle_state}; session will run locally.
                </span>
              ) : !disclosureRead ? (
                <span className="block text-xs text-ink-faint">
                  Review the disclosure above to unlock this option.
                </span>
              ) : null}
            </span>
          </label>
        </div>
      </section>

      {validationError || error ? (
        <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
          {validationError ?? error}
        </p>
      ) : null}

      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" variant="default" size="lg" disabled={starting}>
          {starting ? "Starting interview…" : "Start interview"}
        </Button>
        <span className="text-xs text-ink-faint">
          Press <kbd className="rounded bg-paper-high px-1.5 py-0.5 text-ink-soft">Esc</kbd> to
          pause or <kbd className="rounded bg-paper-high px-1.5 py-0.5 text-ink-soft">Space</kbd>{" "}
          for push-to-talk once started.
        </span>
      </div>
    </form>
  );
}
