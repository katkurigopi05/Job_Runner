/**
 * Client types mirrored from `packages/interview/live/contracts.py` and fetch
 * helpers for `/api/interview/live/*`.
 *
 * Privacy: raw audio bytes exist only in memory while being streamed to the
 * local API and are never persisted or logged.
 */

export type InterviewType =
  | "recruiter_screen"
  | "hr"
  | "behavioral"
  | "technical"
  | "hiring_manager"
  | "system_design"
  | "project_deep_dive"
  | "leadership"
  | "final_round"
  | "salary_negotiation";

export type Difficulty = "easy" | "medium" | "hard" | "adaptive";
export type ActiveDifficulty = "easy" | "medium" | "hard";
export type Interviewer = "friendly" | "neutral" | "challenging";
export type Mode = "mock" | "guided";
export type FeedbackMode = "off" | "minimal" | "guided" | "detailed";
export type VolumeLabel = "ok" | "too_quiet" | "too_loud" | "clipping" | "inaudible";

export type SessionState = "created" | "active" | "paused" | "completed";
export type SessionAction = "start" | "pause" | "resume" | "finish";

export type Phase =
  | "IDLE"
  | "PREPARING"
  | "SPEAKING"
  | "LISTENING"
  | "TRANSCRIBING"
  | "THINKING"
  | "PAUSED"
  | "RECOVERING"
  | "COMPLETED";

export const DURATION_PRESETS = [15, 30, 45, 60] as const;
export const MIN_DURATION_MINUTES = 5;
export const MAX_DURATION_MINUTES = 120;

export const SAMPLE_RATE = 16_000;
export const MAX_CHUNK_BYTES = 2 * 1024 * 1024;
export const MAX_ANSWER_SECONDS = 600;

export interface SessionCreate {
  interview_type: InterviewType;
  difficulty: Difficulty;
  duration_minutes: number;
  interviewer: Interviewer;
  mode: Mode;
  feedback: FeedbackMode;
  application_id: string | null;
  plan_id: string | null;
  resume_id: string | null;
  remote_ai: boolean;
}

export interface Word {
  word: string;
  start: number;
  end: number;
  probability: number | null;
}

export interface DeliveryMetrics {
  duration_s: number;
  words: number;
  words_per_minute: number | null;
  filler_count: number;
  fillers: Record<string, number>;
  long_pauses: number;
  longest_pause_s: number | null;
  repeated_phrases: string[];
  volume: VolumeLabel | null;
  clipping_ratio: number | null;
}

export interface PartialTranscript {
  answer_id: string;
  seq: number;
  text: string;
  stable_text: string;
  audio_s: number;
}

export interface FinalTranscript {
  text: string;
  words: Word[];
  metrics: DeliveryMetrics;
}

export interface EvaluationNote {
  source: "measured" | "rules" | "model";
  category: string;
  status: "pass" | "warn" | "flag" | "not_measured";
  detail: string;
}

export type InterviewerSource = "bank" | "plan" | "resume" | "project" | "model" | "posting";

export interface InterviewerTurn {
  seq: number;
  kind: "question" | "followup" | "closing";
  question_key: string;
  text: string;
  topic: string;
  difficulty: ActiveDifficulty;
  source: InterviewerSource;
  created_at: string;
}

export interface CandidateTurn {
  seq: number;
  answer_id: string;
  question_seq: number;
  text: string;
  corrected: boolean;
  words: Word[];
  metrics: DeliveryMetrics;
  notes: EvaluationNote[];
  created_at: string;
}

export type SessionTurn = InterviewerTurn | CandidateTurn;

export interface AnswerFinalize {
  question_seq: number;
  text: string | null;
}

export interface TurnCorrection {
  text: string;
}

export interface Checkpoint {
  phase: Phase;
  open_answer_id: string | null;
}

export interface SessionView {
  id: string;
  config: SessionCreate;
  state: SessionState;
  elapsed_s: number;
  remaining_s: number;
  current_difficulty: ActiveDifficulty;
  turns: SessionTurn[];
  checkpoint: Checkpoint;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface SessionSummary {
  id: string;
  interview_type: InterviewType;
  state: SessionState;
  questions: number;
  answers: number;
  duration_minutes: number;
  elapsed_s: number;
  created_at: string;
  finished_at: string | null;
}

export interface SessionPage {
  items: SessionSummary[];
  next_cursor: string | null;
}

export interface QuestionReport {
  question_seq: number;
  question: string;
  answer: string | null;
  metrics: DeliveryMetrics | null;
  notes: EvaluationNote[];
}

export interface SessionReport {
  session_id: string;
  questions: QuestionReport[];
  totals: DeliveryMetrics | null;
  next_steps: EvaluationNote[];
  used_remote_ai: boolean;
}

export interface RemoteDisclosure {
  provider: "kaggle";
  sends: string[];
  never_sends: string[];
}

export const MODEL_NOTE_CATEGORIES = ["depth", "relevance", "answered", "outline"] as const;
export type ModelNoteCategory = (typeof MODEL_NOTE_CATEGORIES)[number];

export const POSTING_DISCLOSURE_LINE =
  "the job posting's title and description, when the interview is started from an application";

export const DEFAULT_REVIEW_DISCLOSURE: RemoteDisclosure = {
  provider: "kaggle",
  sends: [
    "each answer's transcript, as text",
    "the question it answered, when it is a question from the question bank",
  ],
  never_sends: [
    "audio or video",
    "answers about work authorization, sponsorship, salary or employment history",
    "questions built from your plans, résumé or project names",
    "résumé text, recruiter mail, profile answers or contact details",
  ],
};

export interface ReviewRequest {
  consent: true;
}

export interface Readiness {
  whisper_model: string;
  whisper_loaded: boolean;
  ffmpeg: boolean;
  kaggle_state: string;
  remote_available: boolean;
  disclosure: RemoteDisclosure;
  review_disclosure?: RemoteDisclosure;
}

export interface SetupApplicationOption {
  id: string;
  label: string;
}

export interface SetupResumeOption {
  id: string;
  label: string;
  isDefault: boolean;
}

export const INTERVIEW_TYPE_LABELS: Record<InterviewType, string> = {
  recruiter_screen: "Recruiter screen",
  hr: "HR screen",
  behavioral: "Behavioral",
  technical: "Technical",
  hiring_manager: "Hiring manager",
  system_design: "System design",
  project_deep_dive: "Project deep dive",
  leadership: "Leadership",
  final_round: "Final round",
  salary_negotiation: "Salary negotiation",
};

export const INTERVIEW_TYPES: readonly InterviewType[] = [
  "recruiter_screen",
  "hr",
  "behavioral",
  "technical",
  "hiring_manager",
  "system_design",
  "project_deep_dive",
  "leadership",
  "final_round",
  "salary_negotiation",
];

export const DIFFICULTY_LABELS: Record<Difficulty, string> = {
  adaptive: "Adaptive",
  easy: "Easy",
  medium: "Medium",
  hard: "Hard",
};

export const INTERVIEWER_LABELS: Record<Interviewer, { label: string; detail: string }> = {
  friendly: { label: "Friendly", detail: "Warm transitions and supportive openers" },
  neutral: { label: "Neutral", detail: "Direct, structured pacing" },
  challenging: { label: "Challenging", detail: "Crisp prompts and direct probing" },
};

export const MODE_LABELS: Record<Mode, { label: string; detail: string }> = {
  mock: { label: "Mock", detail: "Continuous flow with report at the end" },
  guided: { label: "Guided", detail: "Shows coaching notes after each answer" },
};

export const FEEDBACK_LABELS: Record<FeedbackMode, string> = {
  off: "Off during session",
  minimal: "Minimal",
  guided: "Guided",
  detailed: "Detailed",
};

export const PHASE_LABELS: Record<Phase, string> = {
  IDLE: "Ready",
  PREPARING: "Starting",
  SPEAKING: "Interviewer speaking",
  LISTENING: "Listening",
  TRANSCRIBING: "Transcribing",
  THINKING: "Preparing next question",
  PAUSED: "Paused",
  RECOVERING: "Recovering",
  COMPLETED: "Completed",
};

export const SESSION_STATE_LABELS: Record<SessionState, string> = {
  created: "Created",
  active: "Active",
  paused: "Paused",
  completed: "Completed",
};

export const NOTE_STATUS_LABELS: Record<EvaluationNote["status"], string> = {
  pass: "Pass",
  warn: "Watch",
  flag: "Needs work",
  not_measured: "Not measured",
};

export const NOTE_SOURCE_LABELS: Record<EvaluationNote["source"], string> = {
  measured: "Measured",
  rules: "Rules",
  model: "Remote AI",
};

export const INTERVIEWER_SOURCE_LABELS: Record<InterviewerSource, string> = {
  bank: "Question bank",
  plan: "Prep plan",
  resume: "Résumé",
  project: "Project",
  model: "Remote AI",
  posting: "From the posting",
};

export const VOLUME_LABELS: Record<VolumeLabel, string> = {
  ok: "OK",
  too_quiet: "Too quiet",
  too_loud: "Too loud",
  clipping: "Clipping",
  inaudible: "Inaudible",
};

function isPostingDisclosureLine(line: string): boolean {
  const lower = line.toLowerCase();
  return lower.includes("posting") && lower.includes("title") && lower.includes("description");
}

/**
 * Returns the Setup disclosure's `sends` lines for the current selection.
 * Shows the posting title/description line when an application is selected,
 * without duplicating it if the backend already included it.
 */
export function disclosureSendsForSetup(
  disclosure: RemoteDisclosure,
  options: { applicationSelected: boolean; remoteAi?: boolean },
): string[] {
  const withoutPosting = disclosure.sends.filter((line) => !isPostingDisclosureLine(line));
  if (!options.applicationSelected) {
    return withoutPosting;
  }
  const serverPostingLine = disclosure.sends.find((line) => isPostingDisclosureLine(line));
  return [...withoutPosting, serverPostingLine ?? POSTING_DISCLOSURE_LINE];
}

export function hasModelReviewNotes(report: SessionReport): boolean {
  return report.questions.some((question) =>
    question.notes.some((note) => note.source === "model"),
  );
}

export function partitionQuestionNotes(notes: readonly EvaluationNote[]): {
  regularNotes: EvaluationNote[];
  outlines: EvaluationNote[];
} {
  const regularNotes: EvaluationNote[] = [];
  const outlines: EvaluationNote[] = [];
  for (const note of notes) {
    if (note.category === "outline") {
      outlines.push(note);
    } else {
      regularNotes.push(note);
    }
  }
  return { regularNotes, outlines };
}

export function isInterviewerTurn(turn: SessionTurn): turn is InterviewerTurn {
  return "kind" in turn;
}

export function isCandidateTurn(turn: SessionTurn): turn is CandidateTurn {
  return "answer_id" in turn;
}

export function formatClock(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const hrs = Math.floor(safe / 3600);
  const mins = Math.floor((safe % 3600) / 60);
  const secs = safe % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function estimatedQuestionCount(durationMinutes: number): number {
  return Math.max(3, Math.round(durationMinutes / 4));
}

export function createUuid(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export class InterviewLiveApiError extends Error {
  status: number;
  code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = "InterviewLiveApiError";
    this.status = status;
    this.code = code;
  }
}

const PREFIX = "/api/interview/live";

async function parseResponse<T>(res: Response): Promise<T> {
  if (res.status === 204) {
    return undefined as T;
  }
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const errObj =
      body && typeof body === "object" && "error" in body && body.error && typeof body.error === "object"
        ? (body.error as { code?: unknown; message?: unknown })
        : null;
    const code = typeof errObj?.code === "string" ? errObj.code : null;
    const message =
      typeof errObj?.message === "string" && errObj.message
        ? errObj.message
        : `Request failed (${res.status})`;
    throw new InterviewLiveApiError(message, res.status, code);
  }
  return body as T;
}

async function liveFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${PREFIX}${path}`, {
    cache: "no-store",
    ...init,
  });
  return parseResponse<T>(res);
}

export function fetchReadiness(): Promise<Readiness> {
  return liveFetch<Readiness>("/readiness");
}

export function createSession(payload: SessionCreate): Promise<SessionView> {
  return liveFetch<SessionView>("/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function listSessions(params?: { limit?: number; cursor?: string | null }): Promise<SessionPage> {
  const query = new URLSearchParams();
  if (params?.limit !== undefined) query.set("limit", String(params.limit));
  if (params?.cursor) query.set("cursor", params.cursor);
  const qs = query.toString();
  return liveFetch<SessionPage>(`/sessions${qs ? `?${qs}` : ""}`);
}

export function fetchSession(sessionId: string): Promise<SessionView> {
  return liveFetch<SessionView>(`/sessions/${encodeURIComponent(sessionId)}`);
}

export function runSessionAction(sessionId: string, action: SessionAction): Promise<SessionView> {
  return liveFetch<SessionView>(`/sessions/${encodeURIComponent(sessionId)}/${action}`, {
    method: "POST",
  });
}

export function saveCheckpoint(sessionId: string, checkpoint: Checkpoint): Promise<SessionView> {
  return liveFetch<SessionView>(`/sessions/${encodeURIComponent(sessionId)}/checkpoint`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      phase: checkpoint.phase,
      open_answer_id: checkpoint.open_answer_id,
    }),
  });
}

export function requestNextQuestion(sessionId: string): Promise<InterviewerTurn> {
  return liveFetch<InterviewerTurn>(`/sessions/${encodeURIComponent(sessionId)}/next`, {
    method: "POST",
  });
}

export async function uploadAudioChunk(
  sessionId: string,
  answerId: string,
  seq: number,
  pcm: Uint8Array,
): Promise<PartialTranscript> {
  if (pcm.byteLength > MAX_CHUNK_BYTES) {
    throw new InterviewLiveApiError("Audio chunk exceeds maximum allowed size.", 400, "invalid_request");
  }
  const body = new Blob([pcm.slice().buffer], { type: "application/octet-stream" });
  const res = await fetch(
    `${PREFIX}/sessions/${encodeURIComponent(sessionId)}/answers/${encodeURIComponent(answerId)}/audio?seq=${seq}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/octet-stream" },
      body,
      cache: "no-store",
    },
  );
  return parseResponse<PartialTranscript>(res);
}

export interface RetryOptions {
  maxRetries?: number;
  baseDelayMs?: number;
  signal?: AbortSignal;
  uploadFn?: (
    sessionId: string,
    answerId: string,
    seq: number,
    pcm: Uint8Array,
  ) => Promise<PartialTranscript>;
  onAttemptFailed?: (attempt: number, error: unknown, exhausted: boolean) => void;
  onRecovered?: () => void;
}

/** Retry only network errors and 5xx responses; 4xx (including 409 invalid_state) is final. */
export function isRetryableAudioError(error: unknown): boolean {
  if (error instanceof DOMException && error.name === "AbortError") {
    return false;
  }
  if (error instanceof InterviewLiveApiError) {
    return error.status >= 500;
  }
  return true;
}

/** True when the server rejected an audio chunk because the answer was finalized or discarded. */
export function isAudioChunkConflict(error: unknown): boolean {
  return error instanceof InterviewLiveApiError && error.status === 409;
}

function delay(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

export async function uploadAudioChunkWithRetry(
  sessionId: string,
  answerId: string,
  seq: number,
  pcm: Uint8Array,
  options?: RetryOptions,
): Promise<PartialTranscript> {
  const maxRetries = options?.maxRetries ?? 3;
  const baseDelayMs = options?.baseDelayMs ?? 300;
  const uploader = options?.uploadFn ?? uploadAudioChunk;
  let lastError: unknown;
  for (let attempt = 0; attempt <= maxRetries; attempt += 1) {
    if (options?.signal?.aborted) {
      throw new DOMException("Aborted", "AbortError");
    }
    try {
      const partial = await uploader(sessionId, answerId, seq, pcm);
      if (attempt > 0) options?.onRecovered?.();
      return partial;
    } catch (err) {
      lastError = err;
      if (!isRetryableAudioError(err)) {
        throw err;
      }
      const exhausted = attempt === maxRetries;
      options?.onAttemptFailed?.(attempt + 1, err, exhausted);
      if (exhausted) {
        throw err;
      }
      const backoffMs = baseDelayMs * 2 ** attempt;
      await delay(backoffMs, options?.signal);
    }
  }
  throw lastError;
}

export function discardAudio(sessionId: string, answerId: string): Promise<void> {
  return liveFetch<void>(
    `/sessions/${encodeURIComponent(sessionId)}/answers/${encodeURIComponent(answerId)}/audio`,
    { method: "DELETE" },
  );
}

export function finalizeAnswer(
  sessionId: string,
  answerId: string,
  payload: AnswerFinalize,
): Promise<CandidateTurn> {
  return liveFetch<CandidateTurn>(
    `/sessions/${encodeURIComponent(sessionId)}/answers/${encodeURIComponent(answerId)}/finalize`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question_seq: payload.question_seq,
        text: payload.text,
      }),
    },
  );
}

export function correctTurn(
  sessionId: string,
  seq: number,
  payload: TurnCorrection,
): Promise<CandidateTurn> {
  return liveFetch<CandidateTurn>(
    `/sessions/${encodeURIComponent(sessionId)}/turns/${seq}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: payload.text }),
    },
  );
}

export function fetchSessionReport(sessionId: string): Promise<SessionReport> {
  return liveFetch<SessionReport>(`/sessions/${encodeURIComponent(sessionId)}/report`);
}

export function requestSessionReview(
  sessionId: string,
  payload: ReviewRequest = { consent: true },
): Promise<SessionReport> {
  if (payload.consent !== true) {
    return Promise.reject(
      new InterviewLiveApiError(
        "Explicit consent is required before requesting a Kaggle review.",
        400,
        "invalid_request",
      ),
    );
  }
  return liveFetch<SessionReport>(`/sessions/${encodeURIComponent(sessionId)}/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ consent: true }),
  });
}

export function deleteSession(sessionId: string): Promise<void> {
  return liveFetch<void>(`/sessions/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
  });
}

interface RawApplication {
  id: string;
  url: string;
  ats?: string | null;
  status?: string;
}

interface RawCandidate {
  id: string;
}

interface RawResume {
  id: string;
  version: number;
  is_default: boolean;
}

export async function fetchSetupOptions(): Promise<{
  applications: SetupApplicationOption[];
  resumes: SetupResumeOption[];
}> {
  const [appsRes, candRes] = await Promise.all([
    fetch("/api/applications", { cache: "no-store" }).catch(() => null),
    fetch("/api/candidates", { cache: "no-store" }).catch(() => null),
  ]);

  const applications: SetupApplicationOption[] = [];
  if (appsRes?.ok) {
    const rawApps = (await appsRes.json().catch(() => [])) as RawApplication[];
    if (Array.isArray(rawApps)) {
      for (const app of rawApps) {
        if (!app?.id) continue;
        let label = app.url || app.id;
        try {
          const parsed = new URL(app.url);
          const slug = parsed.pathname.split("/").filter(Boolean).slice(-2).join("/");
          label = slug ? `${parsed.hostname} / ${slug}` : parsed.hostname;
        } catch {
          // Keep raw URL string as fallback label.
        }
        applications.push({ id: app.id, label });
      }
    }
  }

  const resumes: SetupResumeOption[] = [];
  if (candRes?.ok) {
    const rawCands = (await candRes.json().catch(() => [])) as RawCandidate[];
    const candidateId = Array.isArray(rawCands) ? rawCands[0]?.id : null;
    if (candidateId) {
      const resumesRes = await fetch(
        `/api/resumes?candidate_id=${encodeURIComponent(candidateId)}`,
        { cache: "no-store" },
      ).catch(() => null);
      if (resumesRes?.ok) {
        const rawResumes = (await resumesRes.json().catch(() => [])) as RawResume[];
        if (Array.isArray(rawResumes)) {
          for (const item of rawResumes) {
            if (!item?.id) continue;
            resumes.push({
              id: item.id,
              label: `v${item.version}${item.is_default ? " · default" : ""}`,
              isDefault: Boolean(item.is_default),
            });
          }
        }
      }
    }
  }

  return { applications, resumes };
}
