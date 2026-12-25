/**
 * What an audio source has to do to feed the Interview Companion
 * (docs/implementation/COMPANION_CONTRACT.md, "Audio"). Types only: the capture
 * lives in `companion-audio.ts`, and the typed path works without one.
 */

export type SourceState = "listening" | "paused" | "lost";

export interface CompanionSourceEvents {
  /** `detail` is a plain sentence: what is being heard, or why it stopped. */
  onState(state: SourceState, detail: string): void;
  /** The level of the chosen source, 0 to 1. */
  onLevel(level: number): void;
  /** One question, once its end is detected. It fills the box and asks nothing. */
  onQuestion(text: string): void;
}

export interface CompanionSource {
  /** Open the source the owner picked. Rejects with a sentence they can read. */
  start(events: CompanionSourceEvents): Promise<void>;
  pause(): void;
  resume(): Promise<void>;
  /** Release every track, buffer and timer. Safe to call twice. */
  stop(): Promise<void>;
}

export type CreateCompanionSource = (sessionId: string) => CompanionSource;
