export const QUESTION_QUIET_MS = 650;
export const QUESTION_STABLE_MS = 250;

export interface QuestionState {
  atMs: number;
  phase: "waiting" | "listening" | "emitted";
  quietSince: number | null;
  changedAt: number;
  text: string;
  normalized: string;
}

export type QuestionEvent =
  | { type: "speech" | "silence" | "noise" | "interruption"; atMs: number }
  | { type: "partial"; atMs: number; text: string };

export const initialQuestionState: QuestionState = {
  atMs: 0,
  phase: "waiting",
  quietSince: null,
  changedAt: 0,
  text: "",
  normalized: "",
};

const questionStart = /^(who|what|when|where|why|how|which|is|are|was|were|do|does|did|have|has|can|could|would|will|should|tell me|walk me through|describe|explain)\b/i;

function looksLikeQuestion(text: string, normalized: string): boolean {
  const words = normalized.split(" ");
  return words.length >= 2 && text.endsWith("?") ||
    words.length >= 4 && questionStart.test(normalized);
}

/**
 * Feed monotonic timestamps on one clock and snapshots scoped to the current
 * utterance. Emit one question until fresh speech. Interruption discards the
 * snapshot. Noise breaks the quiet interval without opening a speech turn.
 */
export function detectQuestion(
  previous: QuestionState,
  event: QuestionEvent,
): { state: QuestionState; question?: string } {
  if (!Number.isFinite(event.atMs) || event.atMs < previous.atMs) return { state: previous };
  const state = { ...previous, atMs: event.atMs };
  switch (event.type) {
    case "interruption":
      return { state: { ...initialQuestionState, atMs: event.atMs } };
    case "speech":
      if (state.phase !== "listening") {
        return { state: { ...initialQuestionState, atMs: event.atMs, phase: "listening" } };
      }
      state.quietSince = null;
      break;
    case "noise":
      state.quietSince = null;
      break;
    case "silence":
      state.quietSince ??= event.atMs;
      break;
    case "partial": {
      if (state.phase !== "listening") break;
      const text = event.text.trim();
      const normalized = text.toLowerCase().replace(/[^\p{L}\p{N}']+/gu, " ").trim();
      if (normalized !== state.normalized) state.changedAt = event.atMs;
      state.text = text;
      state.normalized = normalized;
      break;
    }
  }

  if (state.phase === "listening" && state.quietSince !== null &&
      event.atMs - state.quietSince >= QUESTION_QUIET_MS &&
      event.atMs - state.changedAt >= QUESTION_STABLE_MS &&
      looksLikeQuestion(state.text, state.normalized)) {
    return { state: { ...state, phase: "emitted" }, question: state.text };
  }
  return { state };
}
