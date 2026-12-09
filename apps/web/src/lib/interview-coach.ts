/**
 * Client types, API helpers, and browser media analysis for Interview Coach.
 */

export type QuestionType =
  | "intro"
  | "behavioral"
  | "technical"
  | "situational"
  | "motivation"
  | "other";

export type CategoryId =
  | "overall_performance"
  | "answer_relevance"
  | "pace_of_speech"
  | "um_counter"
  | "vocabulary"
  | "power_words"
  | "filler_words"
  | "pause_counter"
  | "eye_contact"
  | "negative_tone"
  | "length"
  | "authenticity"
  | "volume"
  | "lighting";

export type CategoryStatus = "pass" | "warn" | "flag" | "not_measured";
export type CategorySource = "precomputed" | "estimated" | "llm_judgment" | "none";
export type CoachGrade = "GOLD" | "SILVER" | "BRONZE" | "NOT_PASSED";
export type VolumeLabel = "ok" | "too_quiet" | "too_loud" | "clipping" | "inaudible";
export type LightingLabel = "ok" | "too_dark" | "backlit" | "overexposed";

export interface WordTiming {
  w: string;
  start: number;
  end: number;
}

export interface PauseMetrics {
  count_gt_3s: number;
  longest_sec: number;
  count_gt_0_5s?: number | null;
}

export interface CoachMetrics {
  duration_sec?: number | null;
  word_count?: number | null;
  wpm?: number | null;
  um_per_100?: number | null;
  filler_per_100?: number | null;
  pauses?: PauseMetrics | null;
  fk_grade?: number | null;
  power_words?: string[] | null;
  negative_words?: string[] | null;
  eye_contact_pct?: number | null;
  volume?: VolumeLabel | null;
  lighting?: LightingLabel | null;
}

export interface OverallDimension {
  strengths: string[];
  improvements: string[];
}

export interface CategoryEvaluation {
  id: CategoryId;
  status: CategoryStatus;
  value: number | string | null;
  unit: string | null;
  source: CategorySource;
  verdict: string;
  evidence: string[];
  next_steps: string[];
  details: Record<string, unknown>;
}

export interface TranscriptIssue {
  heard: string;
  likely: string;
  confidence: "high" | "low";
}

export interface ProgressItem {
  id: string;
  before: number | string | null;
  after: number | string | null;
  direction: "improved" | "regressed" | "same";
}

export interface CoachReport {
  grade: CoachGrade;
  headline: string;
  overall: {
    result: "PASSED" | "NOT_PASSED";
    alignment_with_role: OverallDimension;
    clarity: OverallDimension;
    confidence: OverallDimension;
  };
  categories: CategoryEvaluation[];
  action_plan: string[];
  optimized_answer: string;
  original_answer: string;
  transcript_issues: TranscriptIssue[];
  progress: ProgressItem[];
}

export interface GuardSummary {
  checked: number;
  ok: boolean;
  retried: boolean;
  redacted_tokens: string[];
}

export interface CoachAttemptOut {
  id: string;
  application_id: string | null;
  plan_id: string | null;
  question: string;
  question_key: string;
  question_type: QuestionType;
  target_role: string | null;
  grade: CoachGrade;
  mode: "kaggle_qwen4_35b" | "offline_metrics" | "stub";
  model: string | null;
  kaggle_notice: string | null;
  guard: GuardSummary;
  metrics: CoachMetrics;
  report: CoachReport;
  created_at: string;
}

export interface CoachAttemptSummary {
  id: string;
  application_id: string | null;
  plan_id: string | null;
  question: string;
  question_key: string;
  question_type: string;
  target_role: string | null;
  grade: CoachGrade;
  mode: string;
  headline: string;
  wpm: number | null;
  um_per_100: number | null;
  duration_sec: number | null;
  created_at: string;
}

export interface CoachContextOut {
  kaggle_35b: {
    model: string;
    label: string;
    ready: boolean;
    state: string;
    detail: string;
  };
  capabilities: {
    ffmpeg: boolean;
    faster_whisper: boolean;
    mediapipe: boolean;
    textstat: boolean;
  };
  applications: {
    id: string;
    company: string;
    role: string;
    job_description: string;
    submitted_resume_id: string | null;
    questions: string[];
  }[];
  resumes: {
    id: string;
    version: number;
    role: string | null;
    is_default: boolean;
    summary_preview: string;
  }[];
}

export interface MediaAnalysisOut {
  transcript: string;
  words: WordTiming[];
  metrics: CoachMetrics;
  measured_signals: string[];
  notes: string[];
}

export interface CoachReviewRequest {
  question: string;
  question_type: QuestionType;
  target_role?: string | null;
  job_description?: string | null;
  candidate_profile?: string | null;
  transcript: string;
  words?: WordTiming[] | null;
  metrics?: CoachMetrics | null;
  application_id?: string | null;
  plan_id?: string | null;
  resume_id?: string | null;
}

export const CATEGORY_LABELS: Record<CategoryId, string> = {
  overall_performance: "1. Overall Performance",
  answer_relevance: "2. Answer Relevance",
  pace_of_speech: "3. Pace of Speech",
  um_counter: "4. Um Counter",
  vocabulary: "5. Vocabulary",
  power_words: "6. Power Words",
  filler_words: "7. Filler Words",
  pause_counter: "8. Pause Counter",
  eye_contact: "9. Eye Contact",
  negative_tone: "10. Negative Tone",
  length: "11. Length",
  authenticity: "12. Authenticity",
  volume: "13. Volume",
  lighting: "14. Lighting",
};

export const STARTER_QUESTIONS: { label: string; question: string; type: QuestionType }[] = [
  {
    label: "Intro · Tell me about yourself",
    question: "Tell me about yourself.",
    type: "intro",
  },
  {
    label: "Behavioral · Ambiguous technical problem",
    question: "Tell me about a time you diagnosed a hard production or data bug and verified the fix.",
    type: "behavioral",
  },
  {
    label: "Technical · Design decision & trade-offs",
    question: "Walk through a recent system or pipeline design decision you made, the alternative you rejected, and how you tested it.",
    type: "technical",
  },
  {
    label: "Motivation · Why this role",
    question: "Why are you interested in this role and team right now?",
    type: "motivation",
  },
  {
    label: "Situational · Conflicting priorities",
    question: "How would you handle two urgent stakeholder requests when you only have bandwidth to ship one cleanly?",
    type: "situational",
  },
];

export function inferQuestionType(question: string): QuestionType {
  const q = question.toLowerCase();
  if (/tell me about yourself|walk me through your background|introduce yourself/.test(q)) {
    return "intro";
  }
  if (/tell me about a time|describe a situation|give an example of when|conflict|mistake/.test(q)) {
    return "behavioral";
  }
  if (/why this role|why do you want|why are you interested|what excites you/.test(q)) {
    return "motivation";
  }
  if (/how would you|what would you do if|suppose you|if a stakeholder/.test(q)) {
    return "situational";
  }
  if (/design|architect|algorithm|verify|trade-?off|latency|threshold|sql|python|pipeline|test/.test(q)) {
    return "technical";
  }
  return "other";
}

async function parseApiJson<T>(res: Response): Promise<T> {
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const message =
      (body && typeof body === "object" && "error" in body && body.error?.message) ||
      `Request failed (${res.status})`;
    throw new Error(String(message));
  }
  return body as T;
}

export async function fetchCoachContext(): Promise<CoachContextOut> {
  const res = await fetch("/api/interview-coach/context", { cache: "no-store" });
  return parseApiJson<CoachContextOut>(res);
}

export async function analyzeCoachMedia(file: Blob, filename: string): Promise<MediaAnalysisOut> {
  const form = new FormData();
  form.append("file", file, filename);
  const res = await fetch("/api/interview-coach/analyze-media", {
    method: "POST",
    body: form,
  });
  return parseApiJson<MediaAnalysisOut>(res);
}

export async function submitCoachReview(payload: CoachReviewRequest): Promise<CoachAttemptOut> {
  const res = await fetch("/api/interview-coach/review", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseApiJson<CoachAttemptOut>(res);
}

export async function fetchCoachAttempts(params?: {
  application_id?: string;
  plan_id?: string;
  limit?: number;
}): Promise<CoachAttemptSummary[]> {
  const query = new URLSearchParams();
  if (params?.application_id) query.set("application_id", params.application_id);
  if (params?.plan_id) query.set("plan_id", params.plan_id);
  if (params?.limit) query.set("limit", String(params.limit));
  const qs = query.toString();
  const res = await fetch(`/api/interview-coach/attempts${qs ? `?${qs}` : ""}`, {
    cache: "no-store",
  });
  return parseApiJson<CoachAttemptSummary[]>(res);
}

export async function fetchCoachAttempt(id: string): Promise<CoachAttemptOut> {
  const res = await fetch(`/api/interview-coach/attempts/${id}`, { cache: "no-store" });
  return parseApiJson<CoachAttemptOut>(res);
}

/** Sample video frame lighting directly from a live <video> element in the browser. */
export function sampleVideoLighting(video: HTMLVideoElement): LightingLabel | null {
  if (video.videoWidth < 32 || video.videoHeight < 32) return null;
  const canvas = document.createElement("canvas");
  const w = 160;
  const h = Math.max(90, Math.round((video.videoHeight / video.videoWidth) * w));
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.drawImage(video, 0, 0, w, h);
  const data = ctx.getImageData(0, 0, w, h).data;
  const x0 = Math.floor(w * 0.3);
  const x1 = Math.floor(w * 0.7);
  const y0 = Math.floor(h * 0.25);
  const y1 = Math.floor(h * 0.78);
  let centerSum = 0;
  let centerN = 0;
  let bgSum = 0;
  let bgN = 0;
  for (let y = 0; y < h; y += 2) {
    for (let x = 0; x < w; x += 2) {
      const idx = (y * w + x) * 4;
      const lum = 0.2126 * data[idx] + 0.7152 * data[idx + 1] + 0.0722 * data[idx + 2];
      if (x >= x0 && x < x1 && y >= y0 && y < y1) {
        centerSum += lum;
        centerN += 1;
      } else {
        bgSum += lum;
        bgN += 1;
      }
    }
  }
  if (!centerN || !bgN) return null;
  const subj = centerSum / centerN;
  const back = bgSum / bgN;
  if (subj < 48 && back - subj > 50) return "backlit";
  if (subj < 45) return "too_dark";
  if (subj > 225) return "overexposed";
  if (back - subj > 65 && back > 175) return "backlit";
  return "ok";
}

export interface BrowserSpeechSession {
  stop: () => void;
}

interface SpeechRecognitionAlternativeLike {
  transcript: string;
}
interface SpeechRecognitionResultLike {
  isFinal: boolean;
  0: SpeechRecognitionAlternativeLike;
}
interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: ArrayLike<SpeechRecognitionResultLike>;
}
interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: (() => void) | null;
  start: () => void;
  stop: () => void;
}
type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

/** Start browser Web Speech API live capture with word-level timestamp estimation when available. */
export function startBrowserSpeechCapture(
  startedAtMs: number,
  onSegment: (segmentText: string, allWords: WordTiming[]) => void,
): BrowserSpeechSession | null {
  if (typeof window === "undefined") return null;
  const win = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  const Ctor = win.SpeechRecognition ?? win.webkitSpeechRecognition;
  if (!Ctor) return null;
  try {
    const rec = new Ctor();
    const words: WordTiming[] = [];
    let lastEnd = 0;
    rec.continuous = true;
    rec.interimResults = false;
    rec.lang = "en-US";
    rec.onresult = (event) => {
      const nowSec = Math.max(0.1, (performance.now() - startedAtMs) / 1000);
      const parts: string[] = [];
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const res = event.results[i];
        if (!res.isFinal) continue;
        const segText = (res[0]?.transcript ?? "").trim();
        if (!segText) continue;
        parts.push(segText);
        const segWords = segText.split(/\s+/).filter(Boolean);
        const segStart = Math.max(lastEnd, nowSec - Math.min(3.5, segWords.length * 0.36));
        const step = segWords.length > 0 ? Math.max(0.12, (nowSec - segStart) / segWords.length) : 0.25;
        segWords.forEach((token, idx) => {
          const s = Number((segStart + idx * step).toFixed(2));
          const e = Number((s + Math.max(0.1, step * 0.9)).toFixed(2));
          words.push({ w: token, start: s, end: e });
        });
        lastEnd = nowSec;
      }
      if (parts.length > 0) {
        onSegment(parts.join(" "), [...words]);
      }
    };
    rec.onerror = () => undefined;
    rec.start();
    return {
      stop: () => {
        try {
          rec.stop();
        } catch {
          /* already stopped */
        }
      },
    };
  } catch {
    return null;
  }
}

