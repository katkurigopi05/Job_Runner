/** Speaks clauses one after another with a voice on this machine, or not at all. */

import { anyJobApi } from "./anyjob-api.ts";
import { createKokoroVoice } from "./anyjob-kokoro.ts";
import { getVoiceChoice } from "./anyjob-voice-choice.ts";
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

const SAMPLE = "Hello, I'll be your interviewer today. Shall we start?";

export interface Voice {
  /** Makes the sound of a clause that may be said next, without playing it. */
  ready?: (clause: string) => void;
  say: (clause: string) => void;
  cancel: () => void;
}

export interface VoiceEvents {
  /** A clause became audible, or `isAudible` false: there is no voice and it is only shown. */
  onStart: (isAudible: boolean) => void;
  /** Nothing is left to play. */
  onIdle: () => void;
  onError?: () => void;
}

export function hasVoiceFor(language: string): boolean {
  return findVoice(language) !== undefined;
}

function findVoice(language: string) {
  const code = LANGUAGES.find(({ name }) => name === language)?.code;
  return getLocalVoices().find(({ lang }) => code !== undefined && lang.toLowerCase().startsWith(code));
}

function createSystemVoice(language: string, events: VoiceEvents): Voice {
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
    const fail = () => {
      if (mine !== playing) return;
      events.onError?.();
      finish();
    };
    const voice = findVoice(language);
    const handle = voice
      ? speakLocalQuestion({
          text: clause,
          voiceURI: voice.voiceURI,
          onStart: () => { if (mine === playing) events.onStart(true); },
          onEnd: finish,
          onError: fail,
        })
      : null;
    if (handle?.spoken) {
      timer = setTimeout(fail, SLOWEST_START_MS + clause.length * SLOWEST_MS_PER_CHAR);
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

let sound: AudioContext | null = null;

/** The page's one `AudioContext`. A browser lets it play once the owner has pressed something. */
export function openSound(): AudioContext {
  sound ??= new AudioContext();
  return sound;
}

function createEnglishVoice(events: VoiceEvents, fallback: (events: VoiceEvents) => Voice): Voice {
  const voiceId = () => {
    const { isReady, chosen } = getVoiceChoice();
    return isReady ? chosen : null;
  };
  return createKokoroVoice({ voiceId, ask: anyJobApi.speech, openSound, fallback }, events);
}

let sample: Voice | null = null;

export function stopSample(): void {
  sample?.cancel();
  sample = null;
}

/** Says hello in the chosen voice. Another voice in its place would mislead, so a failure is reported. */
export function playSample(onError: () => void): void {
  stopSample();
  const reportInstead = ({ onIdle }: VoiceEvents): Voice => ({
    say: () => { onError(); onIdle(); },
    cancel: () => undefined,
  });
  sample = createEnglishVoice({ onStart: () => undefined, onIdle: () => undefined }, reportInstead);
  sample.say(SAMPLE);
}

/** Kokoro for English while the server has it, and the system's voice otherwise. */
export function createVoice(language: string, events: VoiceEvents): Voice {
  const system = (its: VoiceEvents) => createSystemVoice(language, its);
  const voice = language === "English" ? createEnglishVoice(events, system) : system(events);
  return {
    ready: (clause) => voice.ready?.(clause),
    say(clause) {
      stopSample();
      voice.say(clause);
    },
    cancel: voice.cancel,
  };
}
