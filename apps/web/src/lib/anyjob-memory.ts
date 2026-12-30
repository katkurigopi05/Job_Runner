/** What earlier practices showed: types from `packages/interview/anyjob/memory_view.py`. */

import { send, type SessionView } from "./anyjob-api.ts";

export type Standing = "not_yet" | "partly" | "helped" | "alone";

export interface RememberedSkill {
  name: string;
  standing: Standing | null;
  quote: string;
  times: number;
  last_on: string | null;
  due_on: string | null;
}

export interface TodayQuestion {
  skill: string;
  kind: "recall" | "weak" | "new";
  why: string;
}

export interface RememberedJob {
  key: string;
  title: string;
  level: string;
  employer: string;
  last_on: string;
  interview_on: string | null;
  today: TodayQuestion[];
  skills: RememberedSkill[];
}

export interface SavedPracticeRow {
  id: string;
  job_key: string;
  title: string;
  mode: "interview" | "learn" | "daily";
  ended_at: string;
}

export interface Memory {
  jobs: RememberedJob[];
  practices: SavedPracticeRow[];
  broken: string[];
}

/** Today's practice for a job that is already remembered. */
export type DailyChoice = { mode: "daily"; job_key: string };

export const standingLabel = (standing: Standing | null): string => {
  switch (standing) {
    case "alone":
      return "Shown without help";
    case "helped":
      return "Shown with help";
    case "partly":
      return "Partly shown";
    case "not_yet":
      return "Not shown yet";
    case null:
      return "Not practised yet";
  }
};

export const modeLabel: Record<SavedPracticeRow["mode"], string> = {
  interview: "Interview",
  learn: "Lesson",
  daily: "Daily practice",
};

/** A day without a time. Read as UTC, it would show the day before in America. */
export const dayText = (day: string): string =>
  new Date(`${day}T00:00`).toLocaleDateString("en-GB", { day: "numeric", month: "long" });

export const jobName = ({ title, level, employer }: RememberedJob): string =>
  [title, level, employer].filter(Boolean).join(", ");

const MEMORY = "/memory";
export const PRACTICES_EXPORT_URL = "/api/interview/any-job/memory/export";

export const memoryApi = {
  read: async (signal: AbortSignal): Promise<Memory> => (await send(MEMORY, { signal })).json(),

  start: async (jobKey: string): Promise<SessionView> =>
    (
      await send(`${MEMORY}/daily`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_key: jobKey }),
      })
    ).json(),

  /** An empty day takes the date away. */
  setInterviewDate: async (jobKey: string, day: string): Promise<void> => {
    await send(`${MEMORY}/jobs/${encodeURIComponent(jobKey)}/interview-date`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ on: day || null }),
    });
  },

  forgetJob: async (jobKey: string): Promise<void> => {
    await send(`${MEMORY}/jobs/${encodeURIComponent(jobKey)}`, { method: "DELETE" });
  },

  deletePractice: async (id: string): Promise<void> => {
    await send(`${MEMORY}/practices/${encodeURIComponent(id)}`, { method: "DELETE" });
  },
};
