/**
 * Who has the floor in a spoken interview, decided from events alone.
 *
 * Pure: no DOM, no clock, no timers. `stepTurn` takes a state and an event and
 * returns the next state and what the page should do. Time only moves with the
 * `at` of an event, so the page sends `silence` on every quiet audio frame.
 *
 * What the page owes it:
 * - the first `silence` after `speech` carries the moment the sound ended;
 * - `partial` is everything heard so far in this turn, not only the new words;
 * - `replyWords` is the next piece of the stream, with its own spaces;
 * - `spoken` means nothing is left to play, and is not sent for a playback that
 *   `stopSpeaking` cancelled.
 */

import { ENGLISH_TURN_WORDS } from "./anyjob-turn-words.ts";
import type { TurnWords } from "./anyjob-turn-words.ts";

export const PREPARE_MS = 120;
/**
 * People stop to think after a whole sentence too: at 450 ms, 4 of 5 such pauses
 * were taken for the end of the answer (2026-12-27). The reply and its first sound
 * are made during this wait, so it costs little: they take about as long.
 */
export const CONFIRM_FINISHED_MS = 1350;
export const CONFIRM_UNFINISHED_MS = 1800;
export const CONFIRM_SHORT_MS = 1600;
export const SHORT_ANSWER_WORDS = 4;
export const FIRST_CLAUSE_WORDS = 4;

export type TurnEvent =
  | { type: "speech"; at: number }
  | { type: "silence"; at: number }
  | { type: "partial"; at: number; text: string }
  | { type: "replyWords"; at: number; revision: number; text: string }
  | { type: "replyDone"; at: number; revision: number }
  | { type: "spoken"; at: number }
  | { type: "stop"; at: number };

export type TurnAction =
  | { type: "prepare"; revision: number; text: string }
  | { type: "abandon"; revision: number }
  /** The reply's first clause, to be made into sound now and spoken only after the commit. */
  | { type: "ready"; revision: number; text: string }
  | { type: "commit"; revision: number }
  | { type: "speak"; revision: number; text: string }
  | { type: "stopSpeaking"; revision: number };

export type TurnState = {
  /** `replying` runs from the commit until the reply has been played. */
  readonly phase: "listening" | "replying" | "stopped";
  readonly revision: number;
  readonly text: string;
  readonly heardSpeech: boolean;
  /** When the current silence began; null while the candidate is talking. */
  readonly quietSince: number | null;
  /** The text the current revision was prepared from; null before that. */
  readonly preparedText: string | null;
  /** Reply words that have arrived and are not spoken yet. */
  readonly heldReply: string;
  readonly isReplyDone: boolean;
  /** Whether the first clause was handed over to be made into sound. */
  readonly isReadied: boolean;
  readonly hasSpoken: boolean;
  readonly isPlaying: boolean;
};

/** The first reply answers nobody: the interviewer has the floor from the start. */
export function openingTurn(revision = 0): TurnState {
  return { ...initialTurn(revision), phase: "replying", preparedText: "" };
}

export type TurnStep = { state: TurnState; actions: TurnAction[] };

export function initialTurn(revision = 1): TurnState {
  return {
    phase: "listening",
    revision,
    text: "",
    heardSpeech: false,
    quietSince: null,
    preparedText: null,
    heldReply: "",
    isReplyDone: false,
    isReadied: false,
    hasSpoken: false,
    isPlaying: false,
  };
}

export function wordsOf(text: string): string[] {
  return text
    .toLowerCase()
    .replaceAll("’", "'")
    .split(/\s+/)
    .map((word) => word.replace(/^["'“‘(]+|[.,;:!?…"'”)]+$/g, ""))
    .filter((word) => /[\p{L}\p{N}]/u.test(word));
}

/** How long the silence must last before this text counts as a whole answer. */
export function confirmMs(text: string, lists: TurnWords = ENGLISH_TURN_WORDS): number {
  const words = wordsOf(text);
  if (words.length < SHORT_ANSWER_WORDS) return CONFIRM_SHORT_MS;
  const ending = ` ${words.join(" ")}`;
  const isOpen =
    text.trimEnd().endsWith(",") ||
    [...lists.connecting, ...lists.fillers].some((phrase) =>
      ending.endsWith(` ${phrase.toLowerCase()}`),
    );
  return isOpen ? CONFIRM_UNFINISHED_MS : CONFIRM_FINISHED_MS;
}

/**
 * Cut what can be spoken now. A mark ends a clause only with a space after it,
 * so "Node.js" or "3.5" arriving in pieces is not cut in the middle.
 */
function takeClauses(
  held: string,
  hasSpoken: boolean,
  isDone: boolean,
): { clauses: string[]; rest: string } {
  const clauses: string[] = [];
  let start = 0;
  for (const mark of held.matchAll(/([.?!,;:]+|(?<=\s)[—–-])["'”’)\]]*(?=\s)/g)) {
    const end = mark.index + mark[0].length;
    const clause = held.slice(start, end).trim();
    const isFirst = !hasSpoken && clauses.length === 0;
    const isBoundary = isFirst
      ? wordsOf(clause).length >= FIRST_CLAUSE_WORDS
      : /[.?!]/.test(mark[1]);
    if (!isBoundary) continue;
    clauses.push(clause);
    start = end;
  }
  const rest = held.slice(start);
  if (!isDone) return { clauses, rest };
  return { clauses: rest.trim() ? [...clauses, rest.trim()] : clauses, rest: "" };
}

/** Speak what is ready, and give the floor back once all of it was played. */
function continueReply(state: TurnState): TurnStep {
  const { clauses, rest } = takeClauses(state.heldReply, state.hasSpoken, state.isReplyDone);
  const isPlaying = state.isPlaying || clauses.length > 0;
  if (state.isReplyDone && !isPlaying) {
    return { state: initialTurn(state.revision + 1), actions: [] };
  }
  return {
    state: {
      ...state,
      heldReply: rest,
      hasSpoken: state.hasSpoken || clauses.length > 0,
      isPlaying,
    },
    actions: clauses.map((text) => ({ type: "speak", revision: state.revision, text })),
  };
}

/** Drop a prepared reply, keeping what the candidate has said. */
function abandonPrepared(state: TurnState): TurnStep {
  if (state.preparedText === null) return { state, actions: [] };
  return {
    state: {
      ...initialTurn(state.revision + 1),
      text: state.text,
      heardSpeech: state.heardSpeech,
      quietSince: state.quietSince,
    },
    actions: [{ type: "abandon", revision: state.revision }],
  };
}

/** Prepare, then commit, if the silence has lasted long enough by `at`. */
function settleSilence(state: TurnState, at: number, lists: TurnWords): TurnStep {
  if (state.phase !== "listening" || state.quietSince === null) return { state, actions: [] };
  // A cough is speech with no words: there is nothing to answer.
  if (wordsOf(state.text).length === 0) return { state, actions: [] };
  const quietMs = at - state.quietSince;
  if (quietMs < PREPARE_MS) return { state, actions: [] };

  const { revision, text } = state;
  const actions: TurnAction[] =
    state.preparedText === null ? [{ type: "prepare", revision, text }] : [];
  const prepared = { ...state, preparedText: state.preparedText ?? text };
  if (quietMs < confirmMs(text, lists)) return { state: prepared, actions };

  const reply = continueReply({ ...prepared, phase: "replying" });
  return {
    state: reply.state,
    actions: [...actions, { type: "commit", revision }, ...reply.actions],
  };
}

function onSpeech(state: TurnState): TurnStep {
  if (state.phase === "replying") {
    return {
      state: { ...initialTurn(state.revision + 1), heardSpeech: true },
      actions: [{ type: "stopSpeaking", revision: state.revision }],
    };
  }
  const { state: next, actions } = abandonPrepared(state);
  return { state: { ...next, heardSpeech: true, quietSince: null }, actions };
}

function onPartial(state: TurnState, text: string): TurnStep {
  // The answer is closed at the commit; a late transcript cannot reopen it.
  if (state.phase !== "listening") return { state, actions: [] };
  const next = { ...state, text: text.trim() };
  const isSameWords =
    state.preparedText !== null &&
    wordsOf(state.preparedText).join(" ") === wordsOf(text).join(" ");
  return isSameWords ? { state: next, actions: [] } : abandonPrepared(next);
}

function onReply(state: TurnState, revision: number, text: string, isDone: boolean): TurnStep {
  const isStale = revision !== state.revision || state.preparedText === null;
  if (isStale || state.isReplyDone) return { state, actions: [] };
  const next = { ...state, heldReply: state.heldReply + text, isReplyDone: isDone };
  return state.phase === "replying" ? continueReply(next) : readyVoice(next);
}

/** Before the commit, so the first sound does not have to be made after it. */
function readyVoice(state: TurnState): TurnStep {
  const [first] = takeClauses(state.heldReply, false, state.isReplyDone).clauses;
  if (first === undefined || state.isReadied) return { state, actions: [] };
  return {
    state: { ...state, isReadied: true },
    actions: [{ type: "ready", revision: state.revision, text: first }],
  };
}

function onStop(state: TurnState): TurnStep {
  const { revision } = state;
  const actions: TurnAction[] =
    state.phase === "replying"
      ? [{ type: "stopSpeaking", revision }]
      : abandonPrepared(state).actions;
  return { state: { ...initialTurn(revision + 1), phase: "stopped" }, actions };
}

function applyEvent(state: TurnState, event: TurnEvent): TurnStep {
  switch (event.type) {
    case "speech":
      return onSpeech(state);
    case "silence":
      return state.phase === "listening" && state.heardSpeech && state.quietSince === null
        ? { state: { ...state, quietSince: event.at }, actions: [] }
        : { state, actions: [] };
    case "partial":
      return onPartial(state, event.text);
    case "replyWords":
      return onReply(state, event.revision, event.text, false);
    case "replyDone":
      return onReply(state, event.revision, "", true);
    case "spoken":
      return state.phase === "replying" && state.isPlaying
        ? continueReply({ ...state, isPlaying: false })
        : { state, actions: [] };
    case "stop":
      return onStop(state);
  }
}

export function stepTurn(
  state: TurnState,
  event: TurnEvent,
  lists: TurnWords = ENGLISH_TURN_WORDS,
): TurnStep {
  if (state.phase === "stopped") return { state, actions: [] };
  const applied = applyEvent(state, event);
  const settled = settleSilence(applied.state, event.at, lists);
  return { state: settled.state, actions: [...applied.actions, ...settled.actions] };
}
