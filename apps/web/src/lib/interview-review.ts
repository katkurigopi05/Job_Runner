/**
 * Opt-in AI review for the coding page and the whiteboard (WAVE4_CONTRACT D, E).
 *
 * Mirrors `packages/interview/coding/review.py` by hand. The switch that
 * enables a review lives in component state only: it is off on every page
 * load and never saved, and nothing here is called while it is off.
 */
import type { RemoteDisclosure } from "@/lib/interview-live";

export type ReviewKind = "coding" | "design";
export type ReviewProvider = "kaggle" | "local";

export interface ReviewDisclosures {
  kaggle: RemoteDisclosure;
  local: RemoteDisclosure;
}

export type ReviewFeedback = Readonly<Record<string, readonly string[]>>;

export interface ReviewOut {
  provider: ReviewProvider;
  feedback: ReviewFeedback;
}

export const REVIEW_PROVIDERS: readonly ReviewProvider[] = ["local", "kaggle"];

export const REVIEW_PROVIDER_LABELS: Record<ReviewProvider, { label: string; detail: string }> = {
  local: { label: "Local model", detail: "Ollama on this machine" },
  kaggle: { label: "Kaggle", detail: "your Kaggle notebook, off this machine" },
};

interface FeedbackSection {
  key: string;
  label: string;
}

export const FEEDBACK_SECTIONS: Record<ReviewKind, readonly FeedbackSection[]> = {
  coding: [
    { key: "correctness", label: "Correctness" },
    { key: "complexity", label: "Complexity" },
    { key: "readability", label: "Readability" },
    { key: "edge_cases_missed", label: "Edge cases missed" },
  ],
  design: [
    { key: "requirements", label: "Requirements" },
    { key: "components", label: "Components" },
    { key: "data_flow", label: "Data flow" },
    { key: "scaling", label: "Scaling" },
    { key: "trade_offs", label: "Trade-offs" },
  ],
};

/** The feedback's sections in a fixed order, skipping empty ones and non-text points. */
export function feedbackSections(
  kind: ReviewKind,
  feedback: ReviewFeedback,
): { label: string; points: string[] }[] {
  return FEEDBACK_SECTIONS[kind]
    .map(({ key, label }) => ({
      label,
      points: (Array.isArray(feedback[key]) ? feedback[key] : []).filter(
        (point): point is string => typeof point === "string" && point.trim() !== "",
      ),
    }))
    .filter((section) => section.points.length > 0);
}

export class ReviewApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ReviewApiError";
    this.status = status;
  }
}

async function reviewFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/interview${path}`, { cache: "no-store", ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const message = typeof body?.error?.message === "string" ? body.error.message : "";
    throw new ReviewApiError(message || `Request failed (${res.status})`, res.status);
  }
  return body as T;
}

export function fetchReviewDisclosure(kind: ReviewKind, signal?: AbortSignal): Promise<ReviewDisclosures> {
  return reviewFetch<ReviewDisclosures>(`/${kind}/review/disclosure`, { signal });
}

/**
 * Asks for a review. Call it only after the owner acknowledged `provider`'s
 * disclosure: it tells the API so (`acknowledged: true`), and the API refuses
 * any request without that.
 */
export function requestReview(
  kind: ReviewKind,
  body: Readonly<Record<string, unknown>>,
  provider: ReviewProvider,
): Promise<ReviewOut> {
  return reviewFetch<ReviewOut>(`/${kind}/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...body, provider, acknowledged: true }),
  });
}

/** Why this code cannot be reviewed, or null. Mirrors the API's limits. */
export function codeReviewBlocker(code: string, maxBytes: number): string | null {
  if (code.trim() === "") return "Write some code to review.";
  if (new TextEncoder().encode(code).length > maxBytes) return "The code is over the 64 KiB limit.";
  return null;
}

/** Why this board cannot be reviewed, or null. */
export function designReviewBlocker(promptId: string | null, isWithinLimit: boolean): string | null {
  if (!promptId) return "Pick a prompt to review the board against.";
  if (!isWithinLimit) return "The board is over the 2 MiB limit.";
  return null;
}
