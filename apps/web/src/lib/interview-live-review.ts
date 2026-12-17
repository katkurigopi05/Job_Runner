/**
 * Pure types, selection helpers, and submission reducer for per-answer Kaggle
 * review approval bound to server-issued revisions.
 *
 * Kept free of runtime imports so Node's native test runner (`node --test`)
 * executes it directly with type stripping.
 */

import type { EvaluationNote, RemoteDisclosure, SessionReport } from "@/lib/interview-live";

export const MODEL_NOTE_CATEGORIES = ["depth", "relevance", "answered", "outline"] as const;
export type ModelNoteCategory = (typeof MODEL_NOTE_CATEGORIES)[number];

export type FlagReason = "pay" | "work_authorization" | "employment_history";

export const FLAG_REASON_LABELS: Record<FlagReason, string> = {
  pay: "looks like it mentions pay",
  work_authorization: "work authorization",
  employment_history: "job history",
};

export type ReviewSkipReason = "already_reviewed" | "no_admissible_notes";

export const REVIEW_SKIP_LABELS: Record<ReviewSkipReason, string> = {
  already_reviewed: "Already reviewed",
  no_admissible_notes: "Kaggle returned nothing usable for this answer",
};

export const STALE_REVIEW_MESSAGE = "An answer changed since you looked; please check again.";

export const DEFAULT_REVIEW_DISCLOSURE: RemoteDisclosure = {
  provider: "kaggle",
  sends: [
    "only the answers you tick, exactly as shown",
    "the question each ticked answer replied to, when it is from the question bank",
  ],
  never_sends: [
    "answers you leave unticked",
    "audio or video",
    "questions built from your plans, résumé or project names",
    "résumé text, recruiter mail, profile answers or contact details",
  ],
};

export interface ReviewPreviewItem {
  answer_id: string;
  question_seq: number | null;
  question: string | null;
  answer: string;
  revision: string;
  flagged: boolean;
  flag_reason: FlagReason | null;
}

export interface ReviewPreview {
  items: ReviewPreviewItem[];
  disclosure: RemoteDisclosure;
}

export interface ApprovedAnswer {
  answer_id: string;
  revision: string;
}

export interface ReviewRequest {
  consent: true;
  answers: ApprovedAnswer[];
}

export interface ReviewSkipped {
  answer_id: string;
  reason: ReviewSkipReason;
}

export interface ReviewResult {
  report: SessionReport;
  reviewed: string[];
  skipped: ReviewSkipped[];
}

export function hasModelReviewNotes(report: SessionReport): boolean {
  return report.questions.some((question) =>
    question.notes.some((note) => note.source === "model"),
  );
}

export function allAnswersReviewed(report: SessionReport): boolean {
  const answered = report.questions.filter((question) => Boolean(question.answer));
  return (
    answered.length > 0 &&
    answered.every((question) => question.notes.some((note) => note.source === "model"))
  );
}

export function isPreviewItemReviewed(
  item: ReviewPreviewItem,
  report: SessionReport | null,
  doneAnswerIds?: ReadonlySet<string>,
): boolean {
  if (doneAnswerIds?.has(item.answer_id)) return true;
  if (!report) return false;
  if (item.question_seq !== null) {
    const match = report.questions.find((q) => q.question_seq === item.question_seq);
    if (match) {
      return match.notes.some((note) => note.source === "model");
    }
  }
  return report.questions.some(
    (q) =>
      q.answer !== null && q.answer === item.answer && q.notes.some((n) => n.source === "model"),
  );
}

/**
 * Unflagged, unreviewed answers start ticked; flagged or already-reviewed answers
 * start unticked so the owner explicitly approves any flagged answer.
 */
export function initialSelectedAnswerIds(
  items: readonly ReviewPreviewItem[],
  report: SessionReport | null,
  doneAnswerIds?: ReadonlySet<string>,
): string[] {
  return items
    .filter((item) => !item.flagged && !isPreviewItemReviewed(item, report, doneAnswerIds))
    .map((item) => item.answer_id);
}

/**
 * Preserves the owner's explicit choices after a stale-preview reload:
 * - an unticked answer stays unticked;
 * - a ticked answer whose revision is unchanged stays ticked (unless flagged or done);
 * - an answer whose revision changed, or a new answer, starts unticked even if unflagged;
 * - flagged answers stay unticked.
 */
export function reconcileSelectionOnReload(
  previousItems: readonly ReviewPreviewItem[],
  previousSelectedIds: readonly string[],
  freshItems: readonly ReviewPreviewItem[],
  report: SessionReport | null,
  doneAnswerIds?: ReadonlySet<string>,
): string[] {
  const selectedSet = new Set(previousSelectedIds);
  const previousRevisionById = new Map<string, string>();
  for (const item of previousItems) {
    previousRevisionById.set(item.answer_id, item.revision);
  }
  return freshItems
    .filter((item) => {
      if (item.flagged) return false;
      if (isPreviewItemReviewed(item, report, doneAnswerIds)) return false;
      if (!selectedSet.has(item.answer_id)) return false;
      const prevRevision = previousRevisionById.get(item.answer_id);
      return prevRevision !== undefined && prevRevision === item.revision;
    })
    .map((item) => item.answer_id);
}

export function toggleAnswerSelection(
  selectedIds: readonly string[],
  answerId: string,
  checked: boolean,
): string[] {
  const set = new Set(selectedIds);
  if (checked) {
    set.add(answerId);
  } else {
    set.delete(answerId);
  }
  return Array.from(set);
}

export function orderedApprovedAnswers(
  items: readonly ReviewPreviewItem[],
  selectedIds: readonly string[],
  report: SessionReport | null,
  doneAnswerIds?: ReadonlySet<string>,
): ApprovedAnswer[] {
  const selectedSet = new Set(selectedIds);
  const seen = new Set<string>();
  const approved: ApprovedAnswer[] = [];
  for (const item of items) {
    if (!selectedSet.has(item.answer_id)) continue;
    if (seen.has(item.answer_id)) continue;
    if (isPreviewItemReviewed(item, report, doneAnswerIds)) continue;
    seen.add(item.answer_id);
    approved.push({ answer_id: item.answer_id, revision: item.revision });
  }
  return approved;
}

export function applyReviewResult(
  state: {
    doneIds: ReadonlySet<string>;
    selectedIds: readonly string[];
    skipReasons: Readonly<Record<string, ReviewSkipReason>>;
  },
  result: ReviewResult,
): {
  nextDoneIds: Set<string>;
  nextSelectedIds: string[];
  nextSkipReasons: Record<string, ReviewSkipReason>;
  notice: string | null;
} {
  const nextDoneIds = new Set(state.doneIds);
  const nextSkipReasons: Record<string, ReviewSkipReason> = { ...state.skipReasons };

  for (const id of result.reviewed) {
    nextDoneIds.add(id);
    delete nextSkipReasons[id];
  }

  for (const entry of result.skipped) {
    if (entry.reason === "already_reviewed") {
      nextDoneIds.add(entry.answer_id);
      delete nextSkipReasons[entry.answer_id];
    } else if (entry.reason === "no_admissible_notes") {
      // Do not mark done: keep selectable so the owner can retry later.
      nextSkipReasons[entry.answer_id] = "no_admissible_notes";
    }
  }

  const nextSelectedIds = state.selectedIds.filter((id) => !nextDoneIds.has(id));

  let notice: string | null = null;
  if (result.reviewed.length === 0) {
    const allAlreadyReviewed =
      result.skipped.length > 0 &&
      result.skipped.every((entry) => entry.reason === "already_reviewed");
    notice = allAlreadyReviewed
      ? "No new answers were reviewed — the selected answers were already reviewed."
      : "No answers were reviewed.";
  }

  return { nextDoneIds, nextSelectedIds, nextSkipReasons, notice };
}

export function isStaleReviewError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const candidate = error as { code?: unknown; status?: unknown };
  return candidate.code === "invalid_state" || candidate.status === 409;
}

export type SubmitReviewOutcome =
  | {
      kind: "ok";
      result: ReviewResult;
      nextDoneIds: Set<string>;
      nextSelectedIds: string[];
      nextSkipReasons: Record<string, ReviewSkipReason>;
      notice: string | null;
    }
  | {
      kind: "stale";
      preview: ReviewPreview;
      nextSelectedIds: string[];
      message: string;
    }
  | {
      kind: "stale_reload_failed";
      message: string;
    }
  | {
      kind: "error";
      message: string;
    };

export async function submitApprovedReview(params: {
  sessionId: string;
  approvedAnswers: readonly ApprovedAnswer[];
  previousItems: readonly ReviewPreviewItem[];
  report: SessionReport;
  doneIds: ReadonlySet<string>;
  selectedIds: readonly string[];
  skipReasons: Readonly<Record<string, ReviewSkipReason>>;
  requestReview: (sessionId: string, payload: ReviewRequest) => Promise<ReviewResult>;
  fetchPreview: (sessionId: string) => Promise<ReviewPreview>;
}): Promise<SubmitReviewOutcome> {
  const {
    sessionId,
    approvedAnswers,
    previousItems,
    report,
    doneIds,
    selectedIds,
    skipReasons,
    requestReview,
    fetchPreview,
  } = params;
  try {
    const result = await requestReview(sessionId, {
      consent: true,
      answers: approvedAnswers.map((a) => ({ answer_id: a.answer_id, revision: a.revision })),
    });
    const applied = applyReviewResult({ doneIds, selectedIds, skipReasons }, result);
    return { kind: "ok", result, ...applied };
  } catch (err) {
    if (isStaleReviewError(err)) {
      try {
        const freshPreview = await fetchPreview(sessionId);
        return {
          kind: "stale",
          preview: freshPreview,
          nextSelectedIds: reconcileSelectionOnReload(
            previousItems,
            selectedIds,
            freshPreview.items,
            report,
            doneIds,
          ),
          message: STALE_REVIEW_MESSAGE,
        };
      } catch {
        return {
          kind: "stale_reload_failed",
          message: STALE_REVIEW_MESSAGE,
        };
      }
    }
    const message =
      err instanceof Error && err.message && err.name === "InterviewLiveApiError"
        ? err.message
        : "Could not reach your Kaggle notebook. Nothing was saved.";
    return { kind: "error", message };
  }
}

export function formatSendAnswersLabel(count: number): string {
  return count === 1 ? "Send 1 answer to Kaggle" : `Send ${count} answers to Kaggle`;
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
