/**
 * The companion page's state, as one pure reducer.
 *
 * Every question has a number. A new one takes the next number, which is how
 * both this page and the server know that an answer still on its way belongs
 * to a question the owner has moved on from.
 */
import type { CompanionQuestion, CompanionView, QuestionOrigin } from "./companion";
import type { SourceState } from "./companion-source";

export type ShownState = "not_started" | "listening_off" | "listening" | "paused" | "stopped";

export interface CompanionState {
  session: CompanionView | null;
  draft: { text: string; origin: QuestionOrigin };
  /** The number being corrected, or null for a new question. */
  correcting: number | null;
  /** The number and text sent and not yet answered. */
  pending: number | null;
  pendingText: string | null;
  lastSeq: number;
  /** A heard question waiting because the box was in use. */
  heard: string | null;
  /** The box holds a heard question that the owner neither put there nor changed. */
  untouched: boolean;
  /** Whether a heard question is asked without a press. Off in every new session. */
  autoHints: boolean;
  /** A heard question is in the box and automatic hints are on: ask it now. */
  due: boolean;
  source: { state: SourceState | "off"; detail: string };
  error: string | null;
}

export type CompanionEvent =
  | { type: "opened"; session: CompanionView }
  | { type: "closed" }
  | { type: "typed"; text: string }
  | { type: "correct" }
  | { type: "cancelCorrection" }
  | { type: "asked" }
  | { type: "answered"; question: CompanionQuestion }
  | { type: "failed"; seq: number; message: string }
  | { type: "heard"; text: string }
  | { type: "useHeard" }
  | { type: "useWords"; text: string }
  | { type: "autoHints"; on: boolean }
  | { type: "source"; state: SourceState | "off"; detail: string };

const EMPTY_DRAFT = { text: "", origin: "typed" } as const;

export function initialCompanionState(): CompanionState {
  return {
    session: null,
    draft: EMPTY_DRAFT,
    correcting: null,
    pending: null,
    pendingText: null,
    lastSeq: 0,
    heard: null,
    untouched: false,
    autoHints: false,
    due: false,
    source: { state: "off", detail: "" },
    error: null,
  };
}

export function shownState({ session, source }: CompanionState): ShownState {
  if (!session) return "not_started";
  if (session.state !== "active") return session.state;
  return source.state === "listening" ? "listening" : "listening_off";
}

export const latestQuestion = (state: CompanionState): CompanionQuestion | null =>
  state.session?.questions.at(-1) ?? null;

export function companionReducer(state: CompanionState, event: CompanionEvent): CompanionState {
  switch (event.type) {
    case "opened":
      return open(state, event.session);
    case "closed":
      return initialCompanionState();
    case "typed":
      return {
        ...state,
        draft: { text: event.text, origin: state.draft.text ? state.draft.origin : "typed" },
        untouched: false,
        due: false,
      };
    case "correct": {
      const latest = latestQuestion(state);
      if (!latest) return state;
      return { ...state, correcting: latest.seq, draft: { text: latest.text, origin: latest.origin }, untouched: false };
    }
    case "cancelCorrection":
      return { ...state, correcting: null, draft: EMPTY_DRAFT };
    case "asked": {
      // The server refuses a number below the newest, so a correction that something
      // newer has overtaken is asked as a question of its own.
      const isLatest = state.correcting !== null && state.correcting === state.lastSeq;
      const seq = isLatest ? state.lastSeq : state.lastSeq + 1;
      return {
        ...state, correcting: isLatest ? seq : null, pending: seq, pendingText: state.draft.text,
        lastSeq: seq, due: false, error: null,
      };
    }
    case "answered":
      return answer(state, event.question);
    case "failed":
      if (event.seq !== state.pending) return state;
      return { ...state, pending: null, pendingText: null, error: event.message };
    case "heard":
      return hear(state, event.text);
    case "useHeard":
      if (state.heard === null) return state;
      return { ...inBox(state, state.heard), heard: null };
    case "useWords":
      return inBox(state, event.text);
    case "autoHints":
      return { ...state, autoHints: event.on, due: false };
    case "source":
      return { ...state, source: { state: event.state, detail: event.detail } };
  }
}

function open(state: CompanionState, session: CompanionView): CompanionState {
  const same = state.session?.id === session.id ? state : initialCompanionState();
  const newest = session.questions.at(-1)?.seq ?? 0;
  return { ...same, session, lastSeq: Math.max(same.lastSeq, newest), error: null };
}

/**
 * Keep the answer only if its question is still the one being waited for. What
 * the owner has put in the box since, a correction included, stays theirs.
 */
function answer(state: CompanionState, question: CompanionQuestion): CompanionState {
  if (!state.session || question.seq !== state.pending) return state;
  const earlier = state.session.questions.filter((asked) => asked.seq < question.seq);
  const isOther = state.correcting !== null && state.correcting !== question.seq;
  const isAsked = !isOther && state.draft.text === state.pendingText;
  return {
    ...state,
    session: { ...state.session, questions: [...earlier, question] },
    draft: isAsked ? EMPTY_DRAFT : state.draft,
    correcting: isAsked ? null : state.correcting,
    pending: null,
    pendingText: null,
    error: null,
  };
}

const inBox = (state: CompanionState, text: string): CompanionState => ({
  ...state,
  draft: { text, origin: "audio" },
  untouched: false,
  correcting: null,
});

/**
 * Put a heard question in the box if the owner is not using it: it is empty, or
 * what it holds has been asked. Automatic hints also pass over a heard question
 * nobody changed, so that one failed answer does not end them.
 */
function hear(state: CompanionState, text: string): CompanionState {
  if (state.session?.state !== "active") return state;
  const isAsked = state.pending !== null && state.draft.text === state.pendingText;
  const isEmpty = state.correcting === null && !state.draft.text.trim();
  const isFree = isEmpty || isAsked || (state.autoHints && state.untouched);
  if (!isFree) return { ...state, heard: text };
  return { ...inBox(state, text), heard: null, untouched: true, due: state.autoHints };
}
