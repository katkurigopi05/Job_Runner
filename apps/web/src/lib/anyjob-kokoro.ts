/**
 * Speaks clauses with a Kokoro voice made on this machine's server.
 *
 * Every clause is asked for as soon as it is known, so the next one is ready when
 * the one before it ends. A clause the server cannot make is said by `fallback`.
 */

import type { Voice, VoiceEvents } from "./anyjob-voice.ts";

/** The server's own limit for one request. */
export const MAX_SPEECH_CHARS = 400;
/** How long a clause may keep the interviewer silent once it is its turn. */
export const SLOWEST_SOUND_MS = 5_000;
// A sound that never reports its end would leave the floor taken.
const SLOWEST_END_MS = 2_000;

export interface KokoroPorts {
  /** The voice to use now, or null when only the fallback can speak. */
  voiceId: () => string | null;
  ask: (voice: string, text: string, signal: AbortSignal) => Promise<ArrayBuffer>;
  /** The one `AudioContext` the page keeps. */
  openSound: () => AudioContext;
  fallback: (events: VoiceEvents) => Voice;
}

interface Clause {
  text: string;
  request: AbortController;
  /** Null when there is nothing to wait for; resolves to null when it failed. */
  sound: Promise<AudioBuffer | null> | null;
}

function splitClause(text: string): string[] {
  if (text.length <= MAX_SPEECH_CHARS) return [text];
  const space = text.lastIndexOf(" ", MAX_SPEECH_CHARS);
  const end = space > 0 ? space : MAX_SPEECH_CHARS;
  return [text.slice(0, end), ...splitClause(text.slice(end).trimStart())];
}

export function createKokoroVoice(ports: KokoroPorts, events: VoiceEvents): Voice {
  let waiting: Clause[] = [];
  /** Made before it was known whether it would be said. */
  let early: Clause | null = null;
  let current: Clause | null = null;
  let source: AudioBufferSourceNode | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  /** Rises with every step, so whatever answers an earlier one is ignored. */
  let step = 0;
  const fallback = ports.fallback({ onStart: events.onStart, onIdle: () => next() });

  async function fetchSound(voice: string, text: string, signal: AbortSignal): Promise<AudioBuffer | null> {
    try {
      const wav = await ports.ask(voice, text, signal);
      return signal.aborted ? null : await ports.openSound().decodeAudioData(wav);
    } catch {
      return null; // The fallback says it.
    }
  }

  function prepare(text: string): Clause {
    const request = new AbortController();
    const voice = ports.voiceId();
    return { text, request, sound: voice === null ? null : fetchSound(voice, text, request.signal) };
  }

  function takeEarly(text: string): Clause | null {
    if (early?.text !== text) return null;
    const clause = early;
    early = null;
    return clause;
  }

  function takeStep(): number {
    clearTimeout(timer);
    step += 1;
    return step;
  }

  function stopSource(): void {
    if (!source) return;
    source.onended = null;
    source.stop();
    source.disconnect();
    source = null;
  }

  function next(): void {
    takeStep();
    stopSource();
    const [clause, ...rest] = waiting;
    waiting = rest;
    current = clause ?? null;
    if (clause) void speak(clause);
    else events.onIdle();
  }

  function sayInstead({ text, request, sound }: Clause): void {
    takeStep();
    stopSource();
    request.abort();
    if (sound && events.onError) events.onError();
    else fallback.say(text);
  }

  async function speak(clause: Clause): Promise<void> {
    if (!clause.sound) {
      sayInstead(clause);
      return;
    }
    const mine = step;
    timer = setTimeout(() => sayInstead(clause), SLOWEST_SOUND_MS);
    const buffer = await clause.sound;
    if (mine !== step) return;
    if (!buffer) {
      sayInstead(clause);
      return;
    }
    try {
      const context = ports.openSound();
      if (context.state !== "running") await context.resume();
      if (mine === step) play(context, buffer);
    } catch {
      if (mine === step) sayInstead(clause);
    }
  }

  function play(context: AudioContext, buffer: AudioBuffer): void {
    const playing = context.createBufferSource();
    playing.buffer = buffer;
    playing.connect(context.destination);
    playing.onended = next;
    playing.start();
    source = playing;
    takeStep();
    timer = setTimeout(events.onError ?? next, buffer.duration * 1_000 + SLOWEST_END_MS);
    events.onStart(true);
  }

  return {
    ready(text) {
      early?.request.abort();
      early = prepare(splitClause(text)[0]);
    },
    say(text) {
      waiting = [...waiting, ...splitClause(text).map((clause) => takeEarly(clause) ?? prepare(clause))];
      if (!current) next();
    },
    cancel() {
      takeStep();
      stopSource();
      for (const { request } of current ? [current, ...waiting] : waiting) request.abort();
      early?.request.abort();
      waiting = [];
      current = early = null;
      fallback.cancel();
    },
  };
}
