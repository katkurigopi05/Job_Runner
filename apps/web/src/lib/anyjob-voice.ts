/** Speaks clauses one after another with a voice on this machine, or not at all. */

import { cancelLocalSpeech, getLocalVoices, speakLocalQuestion } from "./interview-live-tts.ts";

/** Languages the form offers, with the code a system voice is found by. */
export const LANGUAGES = [
  { name: "English", code: "en" },
  { name: "Spanish", code: "es" },
  { name: "French", code: "fr" },
  { name: "German", code: "de" },
  { name: "Italian", code: "it" },
  { name: "Portuguese", code: "pt" },
  { name: "Hindi", code: "hi" },
] as const;

// Chrome sometimes never reports the end of an utterance, which would leave the floor taken.
const SLOWEST_MS_PER_CHAR = 150;
const SLOWEST_START_MS = 5_000;

export interface Voice {
  say: (clause: string) => void;
  cancel: () => void;
}

export interface VoiceEvents {
  /** A clause became audible, or `isAudible` false: there is no voice and it is only shown. */
  onStart: (isAudible: boolean) => void;
  /** Nothing is left to play. */
  onIdle: () => void;
}

export function hasVoiceFor(language: string): boolean {
  return findVoice(language) !== undefined;
}

function findVoice(language: string) {
  const code = LANGUAGES.find(({ name }) => name === language)?.code;
  return getLocalVoices().find(({ lang }) => code !== undefined && lang.toLowerCase().startsWith(code));
}

export function createVoice(language: string, events: VoiceEvents): Voice {
  let waiting: string[] = [];
  let isBusy = false;
  let playing = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;

  function next(): void {
    clearTimeout(timer);
    playing += 1;
    const mine = playing;
    const [clause, ...rest] = waiting;
    waiting = rest;
    isBusy = clause !== undefined;
    if (clause === undefined) {
      events.onIdle();
      return;
    }
    const finish = () => { if (mine === playing) next(); };
    const voice = findVoice(language);
    const handle = voice
      ? speakLocalQuestion({
          text: clause,
          voiceURI: voice.voiceURI,
          onStart: () => { if (mine === playing) events.onStart(true); },
          onEnd: finish,
          onError: finish,
        })
      : null;
    if (handle?.spoken) {
      timer = setTimeout(finish, SLOWEST_START_MS + clause.length * SLOWEST_MS_PER_CHAR);
      return;
    }
    events.onStart(false);
    finish();
  }

  return {
    say(clause) {
      waiting = [...waiting, clause];
      if (!isBusy) next();
    },
    cancel() {
      clearTimeout(timer);
      playing += 1;
      waiting = [];
      isBusy = false;
      cancelLocalSpeech();
    },
  };
}
