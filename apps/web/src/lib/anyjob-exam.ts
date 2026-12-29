import { AnyJobRequestError, at, send, type JobChoice, type ResumeSession, type SessionView } from "./anyjob-api.ts";
import type { Report } from "./anyjob-report.ts";

export type ExamFault = "model" | "voice" | "listener" | "page";
export type ExamState = "preparing" | "ready" | "running" | "paused" | "grading" | "sealed" | "failed";

export interface ExamBrief {
  spec_id: string;
  minutes: number;
  pass_mark: number;
  skills: { name: string; weight: number; is_must_pass: boolean }[];
  rules: string[];
}

export interface Disruption {
  kind: ExamFault;
  at_s: number;
  lasted_s: number;
}

export interface ExamView {
  state: ExamState;
  brief: ExamBrief | null;
  seconds_left: number;
  disruptions: Disruption[];
  sealed_id: string | null;
}

export interface SealedExam {
  id: string;
  spec: { rubric: { pass_mark: number } };
  ended_by: "finished" | "time" | "stopped";
  disruptions: Disruption[];
  report: Report;
}

export interface ExamList {
  exams: {
    id: string;
    title: string;
    ended_at: string;
    score: number | null;
    passed: boolean | null;
    state: string;
    repeat_of: string | null;
  }[];
  readiness: {
    state: "not_enough" | "not_ready" | "ready" | "borderline";
    why: string;
    next_action: string;
  } | null;
  broken: string[];
}

const SAVED_EXAM = "any-job-exam";

export type ExamChoice = JobChoice | { mode: "exam"; repeat_of: string };

export function savedExam(): { id: string; job?: ExamChoice } | null {
  try {
    const stored = window.sessionStorage.getItem(SAVED_EXAM);
    return stored ? JSON.parse(stored) : null;
  }
  catch { return null; }
}

export function saveExam(id: string | null, job?: ExamChoice): void {
  try {
    if (id) window.sessionStorage.setItem(SAVED_EXAM, JSON.stringify({ id, job }));
    else window.sessionStorage.removeItem(SAVED_EXAM);
  } catch {
    // The current exam still works when storage is blocked.
  }
}

export const faultLabel: Record<ExamFault, string> = {
  model: "the examiner could not reply",
  voice: "the examiner’s voice stopped working",
  listener: "the microphone or listener stopped working",
  page: "the page was reloaded",
};

export const endLabel: Record<SealedExam["ended_by"], string> = {
  finished: "The examiner finished the exam.",
  time: "Time ran out.",
  stopped: "You ended the exam early.",
};

export const readinessLabel: Record<NonNullable<ExamList["readiness"]>["state"], string> = {
  not_enough: "More exams needed",
  not_ready: "Not ready",
  ready: "Ready",
  borderline: "Almost ready",
};

export const verdict = (passed: boolean | null) =>
  passed === null ? "No pass decision" : passed ? "Passed" : "Did not pass";

export function secondsRemaining(seconds: number, readAt: number, now: number): number {
  return Math.max(0, Math.ceil(seconds - Math.max(0, now - readAt) / 1000));
}

export function clockText(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export const BROKEN_EXAM = "This result was changed or damaged and cannot be trusted.";

const examAt = (id: string) => `/exams/${encodeURIComponent(id)}`;
const action = (id: string, name: string) => `${at(id)}/exam/${name}`;

export const examApi = {
  start: async (id: string, signal: AbortSignal): Promise<SessionView> =>
    (await send(action(id, "start"), { method: "POST", signal })).json(),
  pause: async (id: string, kind: ExamFault, signal: AbortSignal): Promise<SessionView> =>
    (await send(action(id, "pause"), {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind }), signal,
    })).json(),
  resume: async (id: string, signal: AbortSignal): Promise<SessionView> =>
    (await send(action(id, "resume"), { method: "POST", signal })).json(),
  read: async (id: string, signal: AbortSignal): Promise<ResumeSession> =>
    (await send(at(id), { signal })).json(),
  list: async (signal: AbortSignal): Promise<ExamList> =>
    (await send("/exams", { signal })).json(),
  result: async (id: string, signal: AbortSignal): Promise<SealedExam> => {
    try {
      return await (await send(examAt(id), { signal })).json();
    } catch (error) {
      if (error instanceof AnyJobRequestError && error.status === 409) throw new Error(BROKEN_EXAM);
      throw error;
    }
  },
  delete: async (id: string): Promise<void> => {
    await send(examAt(id), { method: "DELETE" });
  },
};
