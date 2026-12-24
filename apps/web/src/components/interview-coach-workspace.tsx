"use client";

import { useCallback, useEffect, useId, useRef, useState, type ChangeEvent } from "react";
import { InterviewCoachReportView } from "@/components/interview-coach-report";
import {
  STARTER_QUESTIONS,
  analyzeCoachMedia,
  fetchCoachAttempt,
  fetchCoachAttempts,
  fetchCoachContext,
  inferQuestionType,
  sampleVideoLighting,
  submitCoachReview,
  type CoachAttemptOut,
  type CoachAttemptSummary,
  type CoachContextOut,
  type CoachMetrics,
  type LightingLabel,
  type QuestionType,
  type VolumeLabel,
  type WordTiming,
} from "@/lib/interview-coach";

const panel = "rounded-xl border border-rule bg-paper-raised p-5 space-y-4";
const field = "mt-1 w-full rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink";
const primaryBtn =
  "rounded-lg bg-brand px-4 py-2 text-sm font-medium text-on-accent disabled:opacity-50";
const secondaryBtn =
  "rounded-lg border border-rule bg-paper px-3 py-1.5 text-sm text-ink disabled:opacity-50";

export interface EmbeddedCoachProps {
  embedded?: boolean;
  applicationId?: string;
  planId?: string;
  initialRole?: string;
  initialCompany?: string;
  initialJobDescription?: string;
  suggestedQuestions?: string[];
}

export function InterviewCoachWorkspace({
  embedded = false,
  applicationId,
  planId,
  initialRole = "",
  initialCompany = "",
  initialJobDescription = "",
  suggestedQuestions = [],
}: EmbeddedCoachProps) {
  const [context, setContext] = useState<CoachContextOut | null>(null);
  const [selectedAppId, setSelectedAppId] = useState<string>(applicationId ?? "");
  const [selectedResumeId, setSelectedResumeId] = useState<string>("");
  const [targetRole, setTargetRole] = useState<string>(initialRole);
  const [jobDescription, setJobDescription] = useState<string>(initialJobDescription);
  const [candidateProfile, setCandidateProfile] = useState<string>("");
  const [question, setQuestion] = useState<string>(
    suggestedQuestions[0] ?? STARTER_QUESTIONS[0].question,
  );
  const [questionType, setQuestionType] = useState<QuestionType>(
    inferQuestionType(suggestedQuestions[0] ?? STARTER_QUESTIONS[0].question),
  );

  const [transcript, setTranscript] = useState<string>("");
  const [words, setWords] = useState<WordTiming[]>([]);
  const [mediaMetrics, setMediaMetrics] = useState<CoachMetrics>({});
  const [mediaNotes, setMediaNotes] = useState<string[]>([]);

  const [captureMode, setCaptureMode] = useState<"record" | "upload" | "text">("record");
  const [useCamera, setUseCamera] = useState<boolean>(false);
  const [recording, setRecording] = useState<boolean>(false);
  const [elapsedSec, setElapsedSec] = useState<number>(0);
  const [analyzingMedia, setAnalyzingMedia] = useState<boolean>(false);
  const [useKaggle, setUseKaggle] = useState(false);
  const sharingDescriptionId = useId();
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [error, setError] = useState<string>("");

  const [manualDuration, setManualDuration] = useState<string>("");
  const [manualEyeContact, setManualEyeContact] = useState<string>("");
  const [manualVolume, setManualVolume] = useState<string>("");
  const [manualLighting, setManualLighting] = useState<string>("");

  const [currentAttempt, setCurrentAttempt] = useState<CoachAttemptOut | null>(null);
  const [history, setHistory] = useState<CoachAttemptSummary[]>([]);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const startedAtRef = useRef<number>(0);
  const timerRef = useRef<number | null>(null);
  const sampledLightingsRef = useRef<LightingLabel[]>([]);
  const mediaCapturedRef = useRef<boolean>(false);
  const reportAnchorRef = useRef<HTMLDivElement | null>(null);

  const loadData = useCallback(async () => {
    try {
      const [ctx, attempts] = await Promise.all([
        fetchCoachContext(),
        fetchCoachAttempts({
          application_id: applicationId,
          plan_id: planId,
          limit: embedded ? 10 : 20,
        }),
      ]);
      setContext(ctx);
      setHistory(attempts);
      if (!embedded && ctx.resumes.length > 0) {
        const def = ctx.resumes.find((r) => r.is_default) ?? ctx.resumes[0];
        setSelectedResumeId((prev) => prev || def.id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [applicationId, embedded, planId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (initialRole) setTargetRole(initialRole);
  }, [initialRole]);

  useEffect(() => {
    if (initialJobDescription) setJobDescription(initialJobDescription);
  }, [initialJobDescription]);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearInterval(timerRef.current);
      streamRef.current?.getTracks().forEach((t) => t.stop());
    };
  }, []);

  useEffect(() => {
    setUseKaggle(false);
  }, [applicationId, planId]);

  function pickApplication(appId: string) {
    setUseKaggle(false);
    setSelectedAppId(appId);
    const app = context?.applications.find((item) => item.id === appId);
    if (!app) return;
    setTargetRole(app.role);
    if (app.job_description) setJobDescription(app.job_description);
    if (app.submitted_resume_id) setSelectedResumeId(app.submitted_resume_id);
    if (app.questions.length > 0) {
      setQuestion(app.questions[0]);
      setQuestionType(inferQuestionType(app.questions[0]));
    }
  }

  function chooseQuestion(q: string, explicitType?: QuestionType) {
    setUseKaggle(false);
    setQuestion(q);
    setQuestionType(explicitType ?? inferQuestionType(q));
  }

  async function startRecording() {
    setError("");
    setMediaNotes([]);
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      setError("Microphone/camera recording is not available in this browser.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: true,
        video: useCamera ? { width: { ideal: 640 }, height: { ideal: 360 }, facingMode: "user" } : false,
      });
      streamRef.current = stream;
      if (useCamera && videoRef.current) {
        videoRef.current.srcObject = stream;
        await videoRef.current.play().catch(() => undefined);
      }
      chunksRef.current = [];
      sampledLightingsRef.current = [];
      startedAtRef.current = performance.now();
      setElapsedSec(0);

      const recorder = new MediaRecorder(stream);
      recorder.ondataavailable = (ev) => {
        if (ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      recorder.onstop = () => {
        const mime = recorder.mimeType || (useCamera ? "video/webm" : "audio/webm");
        const ext = mime.includes("mp4") ? "mp4" : "webm";
        const blob = new Blob(chunksRef.current, { type: mime });
        stream.getTracks().forEach((track) => track.stop());
        streamRef.current = null;
        if (videoRef.current) videoRef.current.srcObject = null;
        void processRecordedBlob(blob, `practice.${ext}`);
      };
      recorderRef.current = recorder;
      recorder.start(500);
      setRecording(true);

      timerRef.current = window.setInterval(() => {
        const secs = Math.floor((performance.now() - startedAtRef.current) / 1000);
        setElapsedSec(secs);
        if (useCamera && videoRef.current) {
          const sample = sampleVideoLighting(videoRef.current);
          if (sample) sampledLightingsRef.current.push(sample);
        }
      }, 1000);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not access microphone or camera.");
    }
  }

  function stopRecording() {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      recorderRef.current.stop();
    }
    setRecording(false);
  }

  function setFieldResetConsent<T>(setter: (value: T) => void, value: T) {
    setter(value);
    setUseKaggle(false);
  }

  function clearMediaSignals() {
    mediaCapturedRef.current = false;
    setWords([]);
    setMediaMetrics({});
    setMediaNotes([]);
    setManualDuration("");
    setManualEyeContact("");
    setManualVolume("");
    setManualLighting("");
  }

  function handleTranscriptChange(next: string) {
    setTranscript(next);
    setUseKaggle(false);
    if (mediaCapturedRef.current) {
      clearMediaSignals();
    } else {
      setWords([]);
    }
  }

  async function processRecordedBlob(blob: Blob, filename: string) {
    if (blob.size === 0) return;
    setUseKaggle(false);
    setAnalyzingMedia(true);
    try {
      const analysis = await analyzeCoachMedia(blob, filename);
      const browserLighting =
        sampledLightingsRef.current.length > 0
          ? sampledLightingsRef.current[Math.floor(sampledLightingsRef.current.length / 2)]
          : undefined;
      const mergedMetrics: CoachMetrics = {
        ...analysis.metrics,
        lighting: analysis.metrics.lighting ?? browserLighting ?? null,
      };
      mediaCapturedRef.current = true;
      setMediaMetrics(mergedMetrics);
      setTranscript(analysis.transcript);
      setWords(analysis.words);
      setMediaNotes(analysis.notes);
      setManualDuration(mergedMetrics.duration_sec ? String(mergedMetrics.duration_sec) : "");
      setManualVolume(mergedMetrics.volume ?? "");
      setManualLighting(mergedMetrics.lighting ?? "");
      setManualEyeContact(
        mergedMetrics.eye_contact_pct !== undefined && mergedMetrics.eye_contact_pct !== null
          ? String(mergedMetrics.eye_contact_pct)
          : "",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setAnalyzingMedia(false);
    }
  }

  async function handleFileUpload(ev: ChangeEvent<HTMLInputElement>) {
    const file = ev.target.files?.[0];
    if (!file) return;
    setError("");
    sampledLightingsRef.current = [];
    await processRecordedBlob(file, file.name);
    ev.target.value = "";
  }

  async function runCoachReview() {
    setError("");
    if (!transcript.trim() && words.length === 0) {
      setError("Record or enter an answer transcript before requesting a coached review.");
      return;
    }
    setUseKaggle(false);
    setSubmitting(true);
    try {
      const metricsPayload: CoachMetrics = { ...mediaMetrics };
      if (manualDuration.trim() && !Number.isNaN(Number(manualDuration))) {
        metricsPayload.duration_sec = Number(manualDuration);
      }
      if (manualEyeContact.trim() && !Number.isNaN(Number(manualEyeContact))) {
        metricsPayload.eye_contact_pct = Number(manualEyeContact);
      }
      if (manualVolume) {
        metricsPayload.volume = manualVolume as VolumeLabel;
      }
      if (manualLighting) {
        metricsPayload.lighting = manualLighting as LightingLabel;
      }

      const hasAnyMetric = Object.values(metricsPayload).some(
        (v) => v !== undefined && v !== null,
      );

      const attempt = await submitCoachReview({
        use_kaggle: useKaggle,
        question: question.trim() || "Tell me about yourself.",
        question_type: questionType,
        target_role: targetRole.trim() || null,
        job_description: jobDescription.trim() || null,
        candidate_profile: candidateProfile.trim() || null,
        transcript: transcript.trim(),
        words: words.length > 0 ? words : null,
        metrics: hasAnyMetric ? metricsPayload : null,
        application_id: (applicationId ?? selectedAppId) || null,
        plan_id: planId ?? null,
        resume_id: selectedResumeId || null,
      });
      setCurrentAttempt(attempt);
      const updatedHistory = await fetchCoachAttempts({
        application_id: applicationId || selectedAppId || undefined,
        plan_id: planId,
        limit: embedded ? 10 : 20,
      });
      setHistory(updatedHistory);
      setTimeout(() => {
        reportAnchorRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 60);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  }

  function handleRetake() {
    setUseKaggle(false);
    setTranscript("");
    clearMediaSignals();
    setCurrentAttempt(null);
  }

  async function openAttempt(id: string) {
    setError("");
    try {
      const loaded = await fetchCoachAttempt(id);
      setUseKaggle(false);
      setCurrentAttempt(loaded);
      setQuestion(loaded.question);
      setQuestionType(loaded.question_type);
      if (loaded.target_role) setTargetRole(loaded.target_role);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  const activeApp = context?.applications.find((a) => a.id === (applicationId ?? selectedAppId));
  const questionPool = Array.from(
    new Set([...suggestedQuestions, ...(activeApp?.questions ?? [])]),
  );

  return (
    <div className="space-y-6">
      <section className={panel}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-lg font-semibold">
              {embedded
                ? `AI Interview Coach (14-category rubric)${initialCompany ? ` · ${initialCompany}` : ""}`
                : "Practice setup & Qwen4 35B-A3B coach"}
            </h2>
            <p className="text-xs text-ink-soft">
              Scores all 14 Big-Interview categories, checks optimized answers with the fabrication guard, and tracks retakes.
            </p>
          </div>
          {context ? (
            <span className="text-xs text-ink-soft" title={context.kaggle_35b.detail}>
              {context.kaggle_35b.state === "unconfigured"
                ? "Kaggle setup needed for AI feedback"
                : "Kaggle configured"}
            </span>
          ) : null}
        </div>

        {!embedded && context ? (
          <div className="grid gap-3 md:grid-cols-2">
            <label className="block text-sm">
              Link to application (optional — auto-fills role & JD)
              <select
                className={field}
                value={selectedAppId}
                onChange={(e) => pickApplication(e.target.value)}
              >
                <option value="">Standalone practice (custom role / JD)</option>
                {context.applications.map((app) => (
                  <option key={app.id} value={app.id}>
                    {app.company ? `${app.company} · ` : ""}
                    {app.role}
                  </option>
                ))}
              </select>
            </label>
            <label className="block text-sm">
              Base résumé for fabrication guard
              <select
                className={field}
                value={selectedResumeId}
                onChange={(e) => setFieldResetConsent(setSelectedResumeId, e.target.value)}
              >
                <option value="">Default candidate résumé</option>
                {context.resumes.map((res) => (
                  <option key={res.id} value={res.id}>
                    v{res.version}
                    {res.role ? ` (${res.role})` : ""}
                    {res.is_default ? " · default" : ""}
                  </option>
                ))}
              </select>
            </label>
          </div>
        ) : null}

        <div className="grid gap-3 md:grid-cols-3">
          <label className="block text-sm md:col-span-2">
            Interview question
            <input
              className={field}
              value={question}
              maxLength={600}
              onChange={(e) => chooseQuestion(e.target.value)}
              placeholder="Tell me about yourself."
            />
          </label>
          <label className="block text-sm">
            Question type
            <select
              className={field}
              value={questionType}
              onChange={(e) => setFieldResetConsent(setQuestionType, e.target.value as QuestionType)}
            >
              <option value="intro">Intro</option>
              <option value="behavioral">Behavioral (STAR · up to 140 s)</option>
              <option value="technical">Technical</option>
              <option value="situational">Situational</option>
              <option value="motivation">Motivation</option>
              <option value="other">Other</option>
            </select>
          </label>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {questionPool.map((q, idx) => (
            <button
              key={`plan-q-${idx}`}
              type="button"
              onClick={() => chooseQuestion(q)}
              className="rounded-md border border-rule bg-paper px-2.5 py-1 text-left text-xs text-ink-soft hover:text-ink"
            >
              Plan Q{idx + 1}: {q.length > 72 ? `${q.slice(0, 72)}…` : q}
            </button>
          ))}
          {questionPool.length === 0 &&
            STARTER_QUESTIONS.map((item) => (
              <button
                key={item.label}
                type="button"
                onClick={() => chooseQuestion(item.question, item.type)}
                className="rounded-md border border-rule bg-paper px-2.5 py-1 text-xs text-ink-soft hover:text-ink"
              >
                {item.label}
              </button>
            ))}
        </div>

        {!embedded ? (
          <details className="rounded-lg border border-rule bg-paper p-3 text-sm">
            <summary className="cursor-pointer font-medium">
              Target role, job description & custom profile text (optional)
            </summary>
            <div className="mt-3 space-y-3">
              <label className="block">
                Target role
                <input
                  className={field}
                  value={targetRole}
                  maxLength={200}
                  onChange={(e) => setFieldResetConsent(setTargetRole, e.target.value)}
                  placeholder="e.g. Senior Backend Engineer"
                />
              </label>
              <label className="block">
                Job description excerpt
                <textarea
                  className={field}
                  rows={3}
                  value={jobDescription}
                  onChange={(e) => setFieldResetConsent(setJobDescription, e.target.value)}
                  placeholder="Paste job requirements to score Alignment with Role..."
                />
              </label>
              <label className="block">
                Candidate profile / résumé override (leave blank to use selected résumé)
                <textarea
                  className={field}
                  rows={3}
                  value={candidateProfile}
                  onChange={(e) => setFieldResetConsent(setCandidateProfile, e.target.value)}
                  placeholder="Optional résumé facts the optimized answer is allowed to cite..."
                />
              </label>
            </div>
          </details>
        ) : null}

        <div className="space-y-3 border-t border-rule pt-4">
          <div className="flex flex-wrap items-center gap-2">
            {(
              [
                ["record", "Record Mic / Camera"],
                ["upload", "Upload Audio / Video"],
                ["text", "Transcript & Signals"],
              ] as const
            ).map(([modeKey, label]) => (
              <button
                key={modeKey}
                type="button"
                onClick={() => setCaptureMode(modeKey)}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                  captureMode === modeKey
                    ? "bg-brand text-on-accent"
                    : "border border-rule bg-paper text-ink-soft"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {captureMode === "record" ? (
            <div className="rounded-lg border border-rule bg-paper p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className="inline-flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={useCamera}
                    disabled={recording}
                    onChange={(e) => setUseCamera(e.target.checked)}
                  />
                  Include webcam video (measures lighting{context?.capabilities.mediapipe ? " & eye contact" : ""})
                </label>
                <div className="flex items-center gap-2">
                  {recording ? (
                    <>
                      <span className="font-mono text-xs text-stop">
                        ● Recording {Math.floor(elapsedSec / 60)}:{String(elapsedSec % 60).padStart(2, "0")}
                      </span>
                      <button type="button" onClick={stopRecording} className={primaryBtn}>
                        Stop & analyze
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      disabled={analyzingMedia}
                      onClick={() => void startRecording()}
                      className={primaryBtn}
                    >
                      Start recording
                    </button>
                  )}
                </div>
              </div>
              {useCamera ? (
                <video
                  ref={videoRef}
                  muted
                  playsInline
                  className="max-h-56 w-full rounded-lg border border-rule bg-side object-cover"
                />
              ) : null}
              <p className="text-xs text-ink-faint">
                After you stop, the recording is transcribed on this Mac (faster-whisper) and analyzed for loudness, clipping, pauses, lighting and eye contact, then discarded. The audio never leaves this Mac.
              </p>
            </div>
          ) : null}

          {captureMode === "upload" ? (
            <div className="rounded-lg border border-rule bg-paper p-4 space-y-2">
              <label className="block text-sm">
                Select recorded answer (.webm, .mp4, .mov, .wav, .mp3, .m4a)
                <input
                  type="file"
                  accept="audio/*,video/*"
                  disabled={analyzingMedia}
                  onChange={(e) => void handleFileUpload(e)}
                  className="mt-2 block w-full text-sm text-ink-soft"
                />
              </label>
              <p className="text-xs text-ink-faint">
                Transcribes the upload on this Mac (faster-whisper) and extracts duration, loudness/clipping, silence pauses, lighting and eye contact, then discards it.
              </p>
            </div>
          ) : null}

          {analyzingMedia ? (
            <p role="status" className="font-mono text-xs text-attn-text">
              Transcribing and analyzing on this Mac…
            </p>
          ) : null}

          {mediaNotes.length > 0 ? (
            <ul className="list-disc pl-5 text-xs text-ink-faint">
              {mediaNotes.map((note, i) => (
                <li key={i}>{note}</li>
              ))}
            </ul>
          ) : null}

          <label className="block text-sm">
            Answer transcript {words.length > 0 ? `(${words.length} timed words captured)` : ""}
            <textarea
              className={field}
              rows={5}
              value={transcript}
              onChange={(e) => handleTranscriptChange(e.target.value)}
              placeholder="Speak with the recorder above or type/paste your verbatim interview answer (including any ums or filler phrases)..."
            />
          </label>

          <details className="rounded-lg border border-rule bg-paper p-3 text-xs">
            <summary className="cursor-pointer font-medium text-ink-soft">
              Measured / optional audio & video signals (leave blank if unmeasured)
            </summary>
            <div className="mt-3 grid gap-3 sm:grid-cols-4">
              <label className="block">
                Duration (sec)
                <input
                  type="number"
                  min="0"
                  step="0.5"
                  className={field}
                  value={manualDuration}
                  onChange={(e) => setManualDuration(e.target.value)}
                  placeholder="e.g. 110"
                />
              </label>
              <label className="block">
                Eye contact (%)
                <input
                  type="number"
                  min="0"
                  max="100"
                  step="1"
                  className={field}
                  value={manualEyeContact}
                  onChange={(e) => setManualEyeContact(e.target.value)}
                  placeholder="not_measured"
                />
              </label>
              <label className="block">
                Volume
                <select
                  className={field}
                  value={manualVolume}
                  onChange={(e) => setManualVolume(e.target.value)}
                >
                  <option value="">not_measured</option>
                  <option value="ok">ok</option>
                  <option value="too_quiet">too_quiet</option>
                  <option value="too_loud">too_loud</option>
                  <option value="clipping">clipping</option>
                </select>
              </label>
              <label className="block">
                Lighting
                <select
                  className={field}
                  value={manualLighting}
                  onChange={(e) => setManualLighting(e.target.value)}
                >
                  <option value="">not_measured</option>
                  <option value="ok">ok</option>
                  <option value="too_dark">too_dark</option>
                  <option value="backlit">backlit</option>
                  <option value="overexposed">overexposed</option>
                </select>
              </label>
            </div>
          </details>

          {error ? (
            <p role="alert" className="rounded-lg bg-stop-soft p-3 text-sm text-stop">
              {error}
            </p>
          ) : null}

          <div className="space-y-1 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={useKaggle}
                disabled={submitting || analyzingMedia || recording}
                aria-describedby={sharingDescriptionId}
                onChange={(e) => setUseKaggle(e.target.checked)}
              />
              Send this answer to my Kaggle notebook for AI feedback
            </label>
            <p id={sharingDescriptionId} className="text-xs text-ink-soft">
              This sends the question, answer transcript, and up to 6,000 characters of the selected
              or submitted résumé or profile text. It also sends the role, job description excerpt, word timings,
              and current and prior attempt metrics when available. Audio, video, and recruiter mail
              are never sent. The filter that holds back pay and job-history questions can miss
              indirect wording, so leave those out of what you send.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              disabled={submitting || analyzingMedia || recording}
              onClick={() => void runCoachReview()}
              className={primaryBtn}
            >
              {submitting ? "Reviewing answer…" : "Get 14-category coached review"}
            </button>
            {currentAttempt ? (
              <button type="button" onClick={handleRetake} className={secondaryBtn}>
                Clear for retake
              </button>
            ) : null}
          </div>
        </div>
      </section>

      <div ref={reportAnchorRef}>
        {currentAttempt ? (
          <InterviewCoachReportView attempt={currentAttempt} onRetake={handleRetake} />
        ) : null}
      </div>

      {history.length > 0 ? (
        <section className={panel}>
          <h3 className="text-base font-semibold">Recent coached attempts</h3>
          <div className="divide-y divide-rule">
            {history.map((item) => (
              <div
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm"
              >
                <div className="space-y-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded bg-paper-high px-2 py-0.5 font-mono text-xs font-semibold">
                      {item.grade}
                    </span>
                    <span className="font-medium text-ink">{item.question}</span>
                    {item.target_role ? (
                      <span className="text-xs text-ink-faint">· {item.target_role}</span>
                    ) : null}
                  </div>
                  <p className="text-xs text-ink-soft">
                    {item.headline}
                    {item.wpm ? ` · ${Math.round(item.wpm)} wpm` : ""}
                    {item.um_per_100 !== null && item.um_per_100 !== undefined
                      ? ` · ${item.um_per_100} ums/100`
                      : ""}
                    {item.duration_sec ? ` · ${Math.round(item.duration_sec)} s` : ""}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void openAttempt(item.id)}
                  className={secondaryBtn}
                >
                  Open report
                </button>
              </div>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
