/**
 * Client types, pure helpers, and fetch wrappers for Wave 2 live interview
 * insights (live delivery strip, analytics, question bank, learning plan, and
 * targeted practice sessions).
 *
 * Mirrored from `packages/interview/live/insight_contracts.py` and
 * `packages/interview/live/contracts.py`.
 *
 * Kept free of runtime imports so Node's native test runner (`node --test`)
 * executes it directly with type stripping.
 */
import { apiUrl } from "./api-url.ts";
import type { ActiveDifficulty, Difficulty, InterviewType, SessionView } from "@/lib/interview-live";

export const MIN_ANSWERS_FOR_WEAKNESS = 5;
export const MAX_PRACTICE_QUESTIONS = 10;
export const COACHING_STRIP_INTERVAL_MS = 1000;
export const COACHING_STRIP_STORAGE_KEY = "jobrunner:interview-live:coaching-strip-enabled";

export type Pace = "slow" | "good" | "fast" | "not_measured";

export interface LiveDelivery {
  words: number;
  words_per_minute: number | null;
  pace: Pace;
  filler_count: number;
  fillers_per_100_words: number | null;
  hint: string | null;
}

export interface SessionPoint {
  session_id: string;
  finished_at: string;
  interview_type: InterviewType;
  answers: number;
  words_per_minute: number | null;
  fillers_per_100_words: number | null;
  star_complete_share: number | null;
  answered_share: number;
}

export interface TypeSummary {
  interview_type: InterviewType;
  sessions: number;
  answers: number;
  words_per_minute: number | null;
  fillers_per_100_words: number | null;
  answered_share: number | null;
}

export type WeaknessCategory = "pace" | "fillers" | "star" | "length" | "answered";

export interface Weakness {
  category: WeaknessCategory;
  value: number;
  target: string;
  over_answers: number;
}

export interface InterviewAnalytics {
  sessions: number;
  answers: number;
  trend: SessionPoint[];
  by_type: TypeSummary[];
  weakest: Weakness[];
}

export interface BankQuestion {
  key: string;
  text: string;
  interview_type: InterviewType;
  topic: string;
  difficulty: ActiveDifficulty;
  times_answered: number;
  last_answered_at: string | null;
}

export interface BankPage {
  items: BankQuestion[];
  total: number;
}

export interface FocusArea {
  weakness: Weakness;
  guidance: string;
  practice: BankQuestion[];
}

export interface LearningPlan {
  focus: FocusArea[];
  note: string | null;
}

export interface PracticeCreate {
  question_keys: string[];
  difficulty?: Difficulty;
  duration_minutes?: number;
}

export interface BankQuestionsFilter {
  type?: InterviewType | "";
  topic?: string;
  difficulty?: ActiveDifficulty | "";
  q?: string;
  limit?: number;
  offset?: number;
}

export const PACE_LABELS: Record<Pace, string> = {
  slow: "Slow",
  good: "Steady",
  fast: "Fast",
  not_measured: "Not measured",
};

export const WEAKNESS_LABELS: Record<WeaknessCategory, string> = {
  pace: "Speaking pace",
  fillers: "Filler words",
  star: "STAR structure",
  length: "Answer length",
  answered: "Answered directly",
};

export function formatWeaknessValue(weakness: Weakness): string {
  switch (weakness.category) {
    case "pace":
      return `${Math.round(weakness.value)} WPM`;
    case "fillers":
      return `${weakness.value.toFixed(1)} / 100w`;
    case "star":
    case "answered":
      return `${Math.round(weakness.value * 100)}%`;
    case "length":
      return `${Math.round(weakness.value)} words`;
  }
}

export function formatPercent(share: number | null): string {
  if (share === null || !Number.isFinite(share)) return "—";
  return `${Math.round(share * 100)}%`;
}

export function formatWpm(wpm: number | null): string {
  if (wpm === null || !Number.isFinite(wpm)) return "—";
  return `${Math.round(wpm)}`;
}

export function formatFillersRate(rate: number | null): string {
  if (rate === null || !Number.isFinite(rate)) return "—";
  return rate.toFixed(1);
}

export function formatShortDate(iso: string): string {
  const parsed = Date.parse(iso);
  if (!Number.isFinite(parsed)) return iso;
  return new Date(parsed).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

export interface ThrottledLiveState {
  displayed: LiveDelivery | null;
  pending: LiveDelivery | null;
  updatedAtMs: number;
}

export function initialThrottledLiveState(): ThrottledLiveState {
  return { displayed: null, pending: null, updatedAtMs: Number.NEGATIVE_INFINITY };
}

/**
 * Pure 1 Hz throttle for the live coaching strip.
 *
 * - Immediately hides and clears pending readings when disabled or unmeasured.
 *   The last display time still governs when a new reading may appear.
 * - Shows the first non-null reading immediately, then updates at most once
 *   every `intervalMs` (default 1000 ms), holding the latest reading in
 *   `pending` for a trailing flush.
 */
export function nextThrottledLiveDelivery(
  prev: ThrottledLiveState,
  next: LiveDelivery | null,
  nowMs: number,
  enabled: boolean,
  intervalMs: number = COACHING_STRIP_INTERVAL_MS,
): ThrottledLiveState {
  if (!enabled || next === null) {
    if (prev.displayed === null && prev.pending === null) return prev;
    return { displayed: null, pending: null, updatedAtMs: prev.updatedAtMs };
  }
  const elapsed = nowMs - prev.updatedAtMs;
  if (elapsed >= intervalMs) {
    return {
      displayed: next,
      pending: null,
      updatedAtMs: nowMs,
    };
  }
  return {
    displayed: prev.displayed,
    pending: next,
    updatedAtMs: prev.updatedAtMs,
  };
}

/**
 * Toggle a bank question key in a practice selection while enforcing the cap.
 */
export function togglePracticeKey(
  selected: readonly string[],
  key: string,
  max: number = MAX_PRACTICE_QUESTIONS,
): string[] {
  if (!key) return [...selected];
  if (selected.includes(key)) {
    return selected.filter((item) => item !== key);
  }
  if (selected.length >= max) {
    return [...selected];
  }
  return [...selected, key];
}

export function buildQuestionsQuery(filters: BankQuestionsFilter): string {
  const params = new URLSearchParams();
  if (filters.type) params.set("type", filters.type);
  const topic = filters.topic?.trim();
  if (topic) params.set("topic", topic);
  if (filters.difficulty) params.set("difficulty", filters.difficulty);
  const q = filters.q?.trim();
  if (q) params.set("q", q);
  if (filters.limit !== undefined) params.set("limit", String(filters.limit));
  if (filters.offset !== undefined && filters.offset > 0) {
    params.set("offset", String(filters.offset));
  }
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

export class InterviewInsightsApiError extends Error {
  status: number;
  code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = "InterviewInsightsApiError";
    this.status = status;
    this.code = code;
  }
}

export function practiceErrorMessage(error: unknown): string {
  if (error instanceof InterviewInsightsApiError && error.code === "invalid_request") {
    return error.message;
  }
  return "Could not start practice. Check that Job Runner is running and try again.";
}

async function insightsFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(apiUrl(`/interview${path}`), {
    cache: "no-store",
    ...init,
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const errObj =
      body &&
      typeof body === "object" &&
      "error" in body &&
      body.error &&
      typeof body.error === "object"
        ? (body.error as { code?: unknown; message?: unknown })
        : null;
    const code = typeof errObj?.code === "string" ? errObj.code : null;
    const message =
      typeof errObj?.message === "string" && errObj.message
        ? errObj.message
        : `Request failed (${res.status})`;
    throw new InterviewInsightsApiError(message, res.status, code);
  }
  return body as T;
}

export function fetchInterviewAnalytics(): Promise<InterviewAnalytics> {
  return insightsFetch<InterviewAnalytics>("/analytics");
}

export function fetchBankQuestions(
  filters: BankQuestionsFilter = {},
  signal?: AbortSignal,
): Promise<BankPage> {
  return insightsFetch<BankPage>(`/questions${buildQuestionsQuery(filters)}`, { signal });
}

export function fetchLearningPlan(): Promise<LearningPlan> {
  return insightsFetch<LearningPlan>("/learning");
}

export async function createPracticeSession(payload: PracticeCreate): Promise<SessionView> {
  const uniqueKeys = Array.from(new Set(payload.question_keys.filter(Boolean)));
  if (uniqueKeys.length < 1 || uniqueKeys.length > MAX_PRACTICE_QUESTIONS) {
    throw new InterviewInsightsApiError(
      `Choose between 1 and ${MAX_PRACTICE_QUESTIONS} questions to practise.`,
      400,
      "invalid_request",
    );
  }
  return insightsFetch<SessionView>("/live/practice", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      question_keys: uniqueKeys,
      difficulty: payload.difficulty ?? "adaptive",
      duration_minutes: payload.duration_minutes ?? 15,
    }),
  });
}
