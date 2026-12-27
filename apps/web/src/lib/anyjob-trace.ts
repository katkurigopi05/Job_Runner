/** How long each reply took, measured by replaying a turn's events. Pure. */
import { ENGLISH_TURN_WORDS } from "./anyjob-turn-words.ts";
import type { TurnWords } from "./anyjob-turn-words.ts";
import { initialTurn, stepTurn } from "./anyjob-turn.ts";
import type { TurnEvent } from "./anyjob-turn.ts";

/** Milliseconds from the candidate's last sound; null when it never happened. */
export type TurnTiming = {
  revision: number;
  prepareMs: number;
  firstWordsMs: number | null;
  /** Null for a revision that was abandoned. */
  commitMs: number | null;
  /** When the first clause was handed to the voice, not when it was audible. */
  firstSpeechMs: number | null;
};

type Mark = Exclude<keyof TurnTiming, "revision" | "prepareMs">;
type Traced = { lastSoundAt: number; timing: TurnTiming };

function markOnce(traced: Traced[], revision: number, mark: Mark, at: number): Traced[] {
  return traced.map((entry) =>
    entry.timing.revision === revision && entry.timing[mark] === null
      ? { ...entry, timing: { ...entry.timing, [mark]: at - entry.lastSoundAt } }
      : entry,
  );
}

/** One entry for each prepared revision, in order. */
export function traceTurns(
  events: readonly TurnEvent[],
  lists: TurnWords = ENGLISH_TURN_WORDS,
): TurnTiming[] {
  let state = initialTurn();
  let quietSince: number | null = null;
  let traced: Traced[] = [];

  for (const event of events) {
    const { at } = event;
    if (event.type === "speech") quietSince = null;
    if (event.type === "silence") quietSince ??= at;
    const isCurrentReply =
      event.type === "replyWords" &&
      event.revision === state.revision &&
      event.text.trim() !== "";
    if (isCurrentReply) traced = markOnce(traced, event.revision, "firstWordsMs", at);

    const step = stepTurn(state, event, lists);
    state = step.state;
    for (const action of step.actions) {
      if (action.type === "prepare" && quietSince !== null) {
        const timing: TurnTiming = {
          revision: action.revision,
          prepareMs: at - quietSince,
          firstWordsMs: null,
          commitMs: null,
          firstSpeechMs: null,
        };
        traced = [...traced, { lastSoundAt: quietSince, timing }];
      } else if (action.type === "commit") {
        traced = markOnce(traced, action.revision, "commitMs", at);
      } else if (action.type === "speak") {
        traced = markOnce(traced, action.revision, "firstSpeechMs", at);
      }
    }
  }
  return traced.map((entry) => entry.timing);
}
