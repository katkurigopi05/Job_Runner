/**
 * The any-job interview's API: types from `packages/interview/anyjob/contracts.py`
 * and calls to `/api/interview/any-job`.
 */

import type { ExamView } from "./anyjob-exam.ts";

export type Mode = "interview" | "learn" | "exam";
/** `daily` is started from the memory, never from the form. */
export type SessionMode = Mode | "daily";
export const isLesson = (mode: SessionMode): boolean => mode === "learn" || mode === "daily";
export type Step = "try" | "hint" | "example" | "transfer" | "close";

export interface JobChoice {
  mode: Mode;
  application_id?: string;
  repeat_of?: string;
  title?: string;
  description?: string;
  level: string;
  employer: string;
  language: string;
  round: string;
  minutes: number;
}

export interface JobSnapshot {
  mode: SessionMode;
  basis: "application" | "posting" | "pasted" | "title_only";
  title: string;
  level: string;
  employer: string;
  language: string;
  round: string;
  minutes: number;
  unknowns: string[];
}

export interface InterviewerTurn {
  snapshot_id: string;
  seq: number;
  move: "open" | "probe" | "clarify" | "challenge" | "change" | "hint" | "close";
  text: string;
  because: string;
  skill_id: string | null;
  /** The lesson's step; null in an interview. */
  step: Step | null;
}

export interface SessionView {
  id: string;
  snapshot_id: string;
  snapshot: JobSnapshot;
  role_map: { skills: { id: string; name: string; is_inferred: boolean }[] } | null;
  detail: string;
  exam?: ExamView | null;
  is_finished?: boolean;
}

export interface ResumeSession extends SessionView {
  turns: (InterviewerTurn | { seq: number; revision: number; text: string })[];
  opening_revision: number;
  revision: number;
  is_finished: boolean;
  pending_reply: { text: string; partial: InterviewerTurn | null } | null;
}

export type ExampleTurn =
  | { speaker: "interviewer"; turn: InterviewerTurn }
  | { speaker: "candidate"; turn: { seq: number; revision: number; text: string } };

export interface ExamplePracticeData {
  version: 1;
  is_invented: true;
  job: JobSnapshot;
  turns: ExampleTurn[];
  report: {
    state: "ready" | "not_enough";
    detail: string;
    score: number | null;
    passed: boolean | null;
    critical_missed: string[];
    criteria: {
      skill: string;
      level: 0 | 1 | 2 | 3 | 4;
      quote: string;
      why: string;
      next_step: string;
    }[];
    not_covered: string[];
  };
}

export interface SpeechVoice {
  id: string;
  name: string;
  about: string;
}

export interface SpeechVoices {
  is_ready: boolean;
  detail: string | null;
  default: string;
  voices: SpeechVoice[];
}

export interface ReplyAsk {
  seq: number;
  revision: number;
  text: string;
  resume_revision?: number;
}

export type ReplyLine =
  | { type: "words"; seq: number; revision: number; text: string }
  | { type: "done"; seq: number; revision: number; turn: InterviewerTurn }
  | { type: "error"; message: string };

/** The server's own limits (`contracts.py`). */
export const MAX_DESCRIPTION_CHARS = 20_000;
export const MAX_ANSWER_CHARS = 8_000;

const ANY_JOB = "/api/interview/any-job";
const JSON_HEADERS = { "Content-Type": "application/json" };

export class AnyJobRequestError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function send(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(`${ANY_JOB}${path}`, { cache: "no-store", ...init });
  if (response.ok) return response;
  const body = (await response.json().catch(() => null)) as { error?: { message?: unknown } } | null;
  const message = body?.error?.message;
  throw new AnyJobRequestError(
    response.status,
    typeof message === "string" && message ? message : `Request failed (${response.status}).`,
  );
}

/** One line of the stream, checked before anything is spoken from it. */
export function readLine(text: string): ReplyLine {
  let line: Record<string, unknown> | null = null;
  try {
    line = JSON.parse(text) as Record<string, unknown> | null;
  } catch {
    // Refused below, with everything else that is not a line.
  }
  const isPlaced = Number.isInteger(line?.seq) && Number.isInteger(line?.revision);
  const turn = line?.turn as Partial<InterviewerTurn> | null | undefined;
  const isWords = line?.type === "words" && isPlaced && typeof line.text === "string";
  const isDone =
    line?.type === "done" && isPlaced && typeof turn?.text === "string" && typeof turn.because === "string";
  const isError = line?.type === "error" && typeof line.message === "string";
  if (!isWords && !isDone && !isError) throw new Error("The interviewer's reply could not be read.");
  return line as unknown as ReplyLine;
}

async function* readLines(response: Response): AsyncGenerator<ReplyLine> {
  if (!response.body) throw new Error("The interviewer's reply was empty.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let held = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      held += done ? decoder.decode() : decoder.decode(value, { stream: true });
      const lines = held.split("\n");
      held = done ? "" : (lines.pop() ?? "");
      for (const line of lines) if (line.trim()) yield readLine(line);
      if (done) return;
    }
  } finally {
    await reader.cancel().catch(() => undefined);
  }
}

export const at = (id: string) => `/sessions/${encodeURIComponent(id)}`;

export const practiceExportUrl = (id: string) => `${ANY_JOB}${at(id)}/export`;

export async function getExample(signal?: AbortSignal): Promise<ExamplePracticeData | null> {
  return (await send("/example", { signal })).json();
}

export const anyJobApi = {
  start: async (choice: JobChoice | { mode: "exam"; repeat_of: string }): Promise<SessionView> =>
    (await send("/sessions", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(choice) })).json(),

  read: async (id: string, signal?: AbortSignal): Promise<ResumeSession> =>
    (await send(at(id), { signal })).json(),

  /** An explicit end can finish even if the page closes during the request. */
  end: async (id: string): Promise<void> => {
    await send(at(id), { method: "DELETE", keepalive: true });
  },

  /** Aborting `signal` stops the model. */
  async *reply(id: string, asked: ReplyAsk, signal: AbortSignal): AsyncGenerator<ReplyLine> {
    yield* readLines(
      await send(`${at(id)}/replies`, {
        method: "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify(asked),
        signal,
      }),
    );
  },

  commit: async (id: string, seq: number, revision: number): Promise<void> => {
    await send(`${at(id)}/replies/${seq}/${revision}/commit`, { method: "POST" });
  },

  /** One chunk of 16 kHz PCM; the answer is the whole transcript so far. */
  hear: async (
    id: string,
    answerId: string,
    seq: number,
    pcm: Uint8Array<ArrayBuffer>,
    signal: AbortSignal,
  ): Promise<{ seq: number; text: string }> =>
    (
      await send(`${at(id)}/audio/${encodeURIComponent(answerId)}?seq=${seq}`, {
        method: "PUT",
        headers: { "Content-Type": "application/octet-stream" },
        body: pcm,
        signal,
      })
    ).json(),

  /** Waits up to `ms` for all the sound sent so far to be written down. */
  heard: async (id: string, answerId: string, ms: number): Promise<{ text: string }> =>
    (await send(`${at(id)}/audio/${encodeURIComponent(answerId)}?wait_ms=${Math.round(ms)}`)).json(),

  voices: async (): Promise<SpeechVoices> => (await send("/voices")).json(),

  /** One clause as WAV. */
  speech: async (voice: string, text: string, signal: AbortSignal): Promise<ArrayBuffer> =>
    (
      await send("/speech", {
        method: "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify({ voice, text }),
        signal,
      })
    ).arrayBuffer(),
};

export type AnyJobApi = typeof anyJobApi;
