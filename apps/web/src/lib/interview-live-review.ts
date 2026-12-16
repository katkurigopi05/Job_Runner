/**
 * Pure types and selection helpers for per-answer Kaggle review approval.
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
  flagged: boolean;
  flag_reason: FlagReason | null;
}

export interface ReviewPreview {
  items: ReviewPreviewItem[];
  disclosure: RemoteDisclosure;
}

export interface ReviewRequest {
  consent: true;
  answer_ids: string[];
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
  locallyReviewedIds?: ReadonlySet<string>,
): boolean {
  if (locallyReviewedIds?.has(item.answer_id)) return true;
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
  locallyReviewedIds?: ReadonlySet<string>,
): string[] {
  return items
    .filter((item) => !item.flagged && !isPreviewItemReviewed(item, report, locallyReviewedIds))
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

export function orderedSelectedAnswerIds(
  items: readonly ReviewPreviewItem[],
  selectedIds: readonly string[],
  report: SessionReport | null,
  locallyReviewedIds?: ReadonlySet<string>,
): string[] {
  const selectedSet = new Set(selectedIds);
  return items
    .filter(
      (item) =>
        selectedSet.has(item.answer_id) && !isPreviewItemReviewed(item, report, locallyReviewedIds),
    )
    .map((item) => item.answer_id);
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
