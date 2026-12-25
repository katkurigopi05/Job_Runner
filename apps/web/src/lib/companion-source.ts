/**
 * What an audio source has to do to feed the Interview Companion
 * (docs/implementation/COMPANION_CONTRACT.md, "Audio"). Types only: the source
 * is `companion-listening.ts`, and the typed path works without one.
 */

export type SourceState = "choosing" | "listening" | "paused" | "lost";

export interface CompanionSourceEvents {
  /** `detail` is a plain sentence: what to do now, or why it stopped. */
  onState(state: SourceState, detail: string): void;
  /** The name of what the owner picked, as far as the browser tells it. */
  onSource(name: string): void;
  /** The level of the chosen source, 0 to 1. */
  onLevel(level: number): void;
  /** What is being said, so far. Shown beside the box, never put in it. */
  onWords(text: string): void;
  /** One question, once its end is detected. It fills the box and asks nothing. */
  onQuestion(text: string): void;
}

export interface CompanionSource {
  /** Ask the owner for a tab, and listen to it. A failure is `onState("lost", why)`. */
  start(events: CompanionSourceEvents): Promise<void>;
  /** Hear nothing and hold no sound, but keep the tab so that `resume` need not ask again. */
  pause(): void;
  resume(): void;
  /** Release every track, buffer and timer. Safe to call twice. No event follows it. */
  stop(): void;
}

export type CreateCompanionSource = (sessionId: string) => CompanionSource;
