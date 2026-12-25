/**
 * The Companion's ears: the tab the owner picked, in half-second chunks, to this
 * Mac's speech model and back as words (`CompanionSource`).
 *
 * Sound goes nowhere but `api`, and only while somebody is talking. One upload
 * runs at a time; what arrives meanwhile goes in the next one, up to where words
 * start again after a pause: the words come back with no times, so two questions
 * in one upload could not be told apart. If the model falls too far behind, the
 * capture stops and says so. There is no other source to fall back to: never the
 * microphone, never a service.
 */
import { CompanionAudio, type CompanionAudioState, type DisplaySource } from "./companion-audio.ts";
import {
  QUESTION_QUIET_MS,
  detectQuestion,
  initialQuestionState,
  type QuestionEvent,
  type QuestionState,
} from "./companion-question.ts";
import {
  MAX_QUESTION_CHARS,
  CompanionApiError,
  dropCompanionSound,
  hearCompanion,
  loadCompanionSpeech,
} from "./companion.ts";
import type { CompanionSource, CompanionSourceEvents, CreateCompanionSource } from "./companion-source.ts";

export interface SpeechApi {
  /** Get the model ready. Rejects when this Mac does not have it. */
  load(signal: AbortSignal): Promise<unknown>;
  hear(utterance: string, seq: number, pcm: Uint8Array<ArrayBuffer>, signal: AbortSignal): Promise<{ text: string }>;
  drop(utterance: string): Promise<unknown>;
}

interface Chunk {
  pcm: Uint8Array;
  startMs: number;
  /** One entry per frame: whether somebody was talking. */
  voiced: boolean[];
}

interface Utterance {
  id: string;
  nextSeq: number;
  startMs: number;
}

const SAMPLES_PER_MS = 16;
const FRAME_MS = 100;
const FRAME_SAMPLES = FRAME_MS * SAMPLES_PER_MS;
/** The quietest sound the mock interview's worklet takes for speech. */
const SPEECH_RMS = 0.015;
const METER_FLOOR_DB = -60;
/** Quiet this long, with no question found, starts the next words afresh. */
const UTTERANCE_GAP_MS = 4000;
/** Half of what the API takes for one utterance. */
const MAX_UTTERANCE_MS = 5 * 60_000;
/** Ten seconds waiting to be sent. Past it the capture's own four-chunk limit applies. */
const MAX_WAITING_CHUNKS = 20;

const CHOOSE = "Pick the tab the call is in, and turn on its sound.";
const LOST = "The connection to the app on this Mac was lost, so listening stopped.";
const REASONS: Record<Exclude<CompanionAudioState, "idle" | "choosing" | "capturing" | "paused">, string> = {
  unsupported: "This browser cannot share a tab's sound. Chrome and Edge can.",
  "permission-denied": "Sharing was cancelled or refused, so nothing is being heard.",
  "permission-revoked": "Permission to share the tab was taken back, so listening stopped.",
  "wrong-source": "That was a whole screen. Pick the one tab the call is in.",
  "no-audio": "What you picked shares no sound. Pick a browser tab, and turn on its sound in the same window.",
  "track-ended": "The tab stopped sharing its sound, so listening stopped.",
  overrun: "This Mac could not keep up with the sound, so listening stopped.",
  failed: "The tab's sound could not be read, so listening stopped.",
};

/** Chrome gives the page an internal id for a tab, not its title. An id is not shown as a name. */
export function sourceName({ surface, label }: DisplaySource): string {
  const name = label.trim();
  if (name && !/^[a-z-]+:/.test(name)) return name;
  return surface === "browser" ? "A browser tab" : "A window";
}

function frameLevels(pcm: Uint8Array): number[] {
  const view = new DataView(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  const samples = pcm.byteLength / 2;
  return Array.from({ length: Math.floor(samples / FRAME_SAMPLES) }, (_, frame) => {
    let energy = 0;
    for (let i = frame * FRAME_SAMPLES; i < (frame + 1) * FRAME_SAMPLES; i += 1) {
      energy += (view.getInt16(i * 2, true) / 32768) ** 2;
    }
    return Math.sqrt(energy / FRAME_SAMPLES);
  });
}

function meterLevel(rms: number): number {
  if (rms <= 0) return 0;
  return Math.min(1, Math.max(0, 1 - (20 * Math.log10(rms)) / METER_FLOOR_DB));
}

function joined(chunks: Chunk[]): Uint8Array<ArrayBuffer> {
  const all = new Uint8Array(chunks.reduce((bytes, { pcm }) => bytes + pcm.byteLength, 0));
  let offset = 0;
  for (const { pcm } of chunks) {
    all.set(pcm, offset);
    offset += pcm.byteLength;
  }
  return all;
}

/**
 * The chunk where words start again after a quiet long enough to end a question,
 * or the number of chunks if none does. `quietSince` is the quiet before them.
 */
function nextWordsAt(chunks: Chunk[], hasWords: boolean, quietSince: number | null): number {
  let isAfterWords = hasWords;
  let since = quietSince;
  for (const [index, { startMs, voiced }] of chunks.entries()) {
    for (const [frame, isVoiced] of voiced.entries()) {
      const atMs = startMs + frame * FRAME_MS;
      if (!isVoiced) {
        if (isAfterWords) since ??= atMs + FRAME_MS;
        continue;
      }
      if (since !== null && atMs - since >= QUESTION_QUIET_MS) return index;
      isAfterWords = true;
      since = null;
    }
  }
  return chunks.length;
}

/** A question comes at the end of what was said, so the end is what is kept. */
const fitted = (text: string) =>
  text.length <= MAX_QUESTION_CHARS ? text : text.slice(-MAX_QUESTION_CHARS).replace(/^\S*\s+/, "");

class Listening implements CompanionSource {
  private readonly api: SpeechApi;
  private readonly life = new AbortController();
  private uploads = new AbortController();
  private events?: CompanionSourceEvents;
  private capture?: CompanionAudio;
  private ready: Promise<void> = Promise.resolve();
  private sending?: Promise<void>;
  private waiting: Chunk[] = [];
  /** The last quiet chunk before a first word, which may hold its first sound. */
  private before?: Chunk;
  private heardMs = 0;
  private utterance?: Utterance;
  private detector: QuestionState = initialQuestionState;

  constructor(api: SpeechApi) {
    this.api = api;
  }

  async start(events: CompanionSourceEvents): Promise<void> {
    if (this.events || this.life.signal.aborted) return;
    this.events = events;
    this.ready = this.api.load(this.life.signal).then(
      () => undefined,
      (error: unknown) => this.lose(reasonOf(error)),
    );
    this.capture = new CompanionAudio({
      acceptsSource: (source) => {
        events.onSource(sourceName(source));
        return true;
      },
      onChunk: ({ pcm }) => this.take(pcm),
      onState: (state) => this.follow(state),
    });
    await this.capture.start();
  }

  pause(): void {
    this.capture?.pause();
  }

  resume(): void {
    this.capture?.resume();
  }

  stop(): void {
    this.events = undefined;
    this.life.abort();
    this.forget();
    this.capture?.stop();
  }

  private lose(detail: string): void {
    const { events } = this;
    this.stop();
    events?.onLevel(0);
    events?.onState("lost", detail);
  }

  private follow(state: CompanionAudioState): void {
    if (state === "idle") return;
    if (state === "choosing") this.events?.onState("choosing", CHOOSE);
    else if (state === "capturing") this.events?.onState("listening", "");
    else if (state === "paused") {
      this.forget();
      this.events?.onLevel(0);
      this.events?.onState("paused", "");
    } else this.lose(REASONS[state]);
  }

  /** Drop every sound held here and on the API, and the upload under way. */
  private forget(): void {
    this.uploads.abort();
    this.uploads = new AbortController();
    this.waiting = [];
    this.before = undefined;
    this.endUtterance();
  }

  private endUtterance(): void {
    const { utterance } = this;
    this.utterance = undefined;
    this.detector = initialQuestionState;
    // A goodbye that does not arrive is safe: the API drops sound that stops coming.
    if (utterance) this.api.drop(utterance.id).catch(() => undefined);
  }

  private async take(pcm: Uint8Array): Promise<void> {
    if (!this.events) return;
    const levels = frameLevels(pcm);
    const voiced = levels.map((rms) => rms >= SPEECH_RMS);
    this.waiting.push({ pcm, startMs: this.heardMs, voiced });
    this.heardMs += voiced.length * FRAME_MS;
    this.events.onLevel(meterLevel(Math.max(...levels)));
    this.sending ??= this.send();
    if (this.waiting.length >= MAX_WAITING_CHUNKS) await this.sending;
  }

  private async send(): Promise<void> {
    await this.ready;
    while (this.waiting.length > 0) {
      const { signal } = this.uploads;
      try {
        await this.hear(this.nextUpload(), signal);
      } catch (error) {
        if (!signal.aborted) this.lose(reasonOf(error));
      }
    }
    this.sending = undefined;
  }

  /** What is waiting, up to where words start again after a pause. */
  private nextUpload(): Chunk[] {
    let end = nextWordsAt(this.waiting, this.utterance !== undefined, this.detector.quietSince);
    if (end === 0) {
      // The pause ends inside this chunk. If it ended a question, the chunk belongs to the next one.
      const { startMs, voiced } = this.waiting[0];
      this.asks({ type: "silence", atMs: startMs + voiced.indexOf(true) * FRAME_MS });
      end = nextWordsAt(this.waiting, this.utterance !== undefined, null);
    }
    // At least one, or the loop that sends would never end.
    return this.waiting.splice(0, Math.max(1, end));
  }

  private async hear(chunks: Chunk[], signal: AbortSignal): Promise<void> {
    const spoken = this.utterance ? chunks : this.fromFirstWord(chunks);
    if (spoken.length === 0) return;
    this.utterance ??= { id: crypto.randomUUID(), nextSeq: 0, startMs: spoken[0].startMs };
    const { utterance } = this;
    const seq = utterance.nextSeq;
    utterance.nextSeq += 1;
    const { text } = await this.api.hear(utterance.id, seq, joined(spoken), signal);
    if (signal.aborted) return;
    this.events?.onWords(fitted(text));
    const last = spoken.at(-1);
    this.before = last?.voiced.includes(true) ? undefined : last;
    this.listenFor(spoken, text, utterance);
  }

  private fromFirstWord(chunks: Chunk[]): Chunk[] {
    const first = chunks.findIndex(({ voiced }) => voiced.includes(true));
    if (first === -1) {
      this.before = chunks.at(-1);
      return [];
    }
    const lead = first > 0 ? chunks[first - 1] : this.before;
    this.before = undefined;
    return lead ? [lead, ...chunks.slice(first)] : chunks;
  }

  /**
   * Look for the end of a question. `text` covers every one of these chunks, so it
   * is read before any quiet that could end one: at their first word, or at once.
   */
  private listenFor(chunks: Chunk[], text: string, utterance: Utterance): void {
    let atMs = chunks[0].startMs;
    let isRead = !chunks.some(({ voiced }) => voiced.includes(true));
    if (isRead && this.asks({ type: "partial", atMs, text })) return;
    for (const { startMs, voiced } of chunks) {
      for (const [frame, isVoiced] of voiced.entries()) {
        atMs = startMs + (frame + 1) * FRAME_MS;
        if (this.asks({ type: isVoiced ? "speech" : "silence", atMs })) return;
        if (!isVoiced || isRead) continue;
        isRead = true;
        if (this.asks({ type: "partial", atMs, text })) return;
      }
    }
    const { quietSince } = this.detector;
    const isOver = quietSince !== null && atMs - quietSince >= UTTERANCE_GAP_MS;
    if (isOver || atMs - utterance.startMs >= MAX_UTTERANCE_MS) this.endUtterance();
  }

  private asks(event: QuestionEvent): boolean {
    const { state, question } = detectQuestion(this.detector, event);
    this.detector = state;
    if (!question) return false;
    this.endUtterance();
    this.events?.onQuestion(fitted(question));
    return true;
  }
}

/** The API's own sentence when it gave one. Anything else means it was not reached. */
const reasonOf = (error: unknown) => (error instanceof CompanionApiError ? error.message : LOST);

export const listenWith = (api: SpeechApi): CompanionSource => new Listening(api);

export const createCompanionListening: CreateCompanionSource = (sessionId) =>
  listenWith({
    load: (signal) => loadCompanionSpeech(sessionId, signal),
    hear: (utterance, seq, pcm, signal) => hearCompanion(sessionId, utterance, seq, pcm, signal),
    drop: (utterance) => dropCompanionSound(sessionId, utterance),
  });
