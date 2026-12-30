import { at, send } from "./anyjob-api";

interface Criterion {
  skill: string;
  level: 0 | 1 | 2 | 3 | 4;
  quote: string;
  why: string;
  next_step: string;
}

export interface Report {
  state: "judging" | "ready" | "not_enough" | "failed";
  detail: string;
  score: number | null;
  passed: boolean | null;
  critical_missed: string[];
  criteria: Criterion[];
  not_covered: string[];
}

interface TaughtSkill {
  skill: string;
  note: string;
}

interface NextPractice {
  on: string;
  skill: string;
  action: string;
}

/** How a lesson ended. It has no score. */
interface Lesson {
  state: "taught";
  without_help: TaughtSkill[];
  with_help: TaughtSkill[];
  not_yet: TaughtSkill[];
  not_reached: string[];
  try_first: string;
  /** Null when nothing was saved, so nothing comes back. */
  next?: NextPractice | null;
}

export type RequestReport = (id: string, signal: AbortSignal) => Promise<Report | Lesson>;

export const finish: RequestReport = async (id, signal) =>
  (await send(`${at(id)}/finish`, { method: "POST", signal })).json();

export const report: RequestReport = async (id, signal) =>
  (await send(`${at(id)}/report`, { signal })).json();

export const retry: RequestReport = async (id, signal) =>
  (await send(`${at(id)}/report`, { method: "POST", signal })).json();

const LEVELS = ["not shown", "weak", "partly", "good", "strong"] as const;
type Skill = Omit<Criterion, "level"> & { level: (typeof LEVELS)[number] };
export type ReportView =
  | { state: "judging" | "failed"; message: string }
  | { state: "taught"; message: string; groups: { title: string; skills: TaughtSkill[] }[]; next: NextPractice | null }
  | { state: "not_enough"; message: string; notCovered: string[] }
  | { state: "ready"; score: string; disclaimer: string; criticalMissed: string[]; skills: Skill[]; notCovered: string[] };

function lessonView(lesson: Lesson): ReportView {
  const groups = [
    { title: "Shown without help", skills: lesson.without_help },
    { title: "Shown with help", skills: lesson.with_help },
    { title: "Not yet", skills: lesson.not_yet },
    { title: "Not reached in this lesson", skills: lesson.not_reached.map((skill) => ({ skill, note: "" })) },
  ];
  return {
    state: "taught",
    message: lesson.try_first ? `Next time, try this first: ${lesson.try_first}.` : "You showed every skill without help.",
    groups: groups.filter(({ skills }) => skills.length > 0),
    next: lesson.next ?? null,
  };
}

export function reportView(reply: Report, passMark: number): Exclude<ReportView, { state: "taught" }>;
export function reportView(reply: Report | Lesson, passMark?: number): ReportView;
export function reportView(reply: Report | Lesson, passMark = 70): ReportView {
  switch (reply.state) {
    case "taught":
      return lessonView(reply);
    case "judging":
      return { state: "judging", message: "Reading your answers." };
    case "failed":
      return { state: "failed", message: reply.detail || "We couldn't read your answers." };
    case "not_enough":
      return {
        state: "not_enough",
        message: reply.detail || "There weren't enough answers to give a score.",
        notCovered: reply.not_covered,
      };
    case "ready":
      return {
        state: "ready",
        score: `${reply.score} of 100. The pass mark is ${passMark}.`,
        disclaimer: "A practice score from a model. It is not a prediction of a real interview.",
        criticalMissed: reply.critical_missed,
        skills: [...reply.criteria]
          .sort((a, b) => a.level - b.level)
          .map((skill) => ({ ...skill, level: LEVELS[skill.level] })),
        notCovered: reply.not_covered,
      };
  }
}

function waitForNextRead(signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(done, 2_000);
    function done() {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    }
    signal.addEventListener("abort", done, { once: true });
    if (signal.aborted) done();
  });
}

/** One attempt, including time spent waiting for the API to answer. */
export async function watchReport(
  id: string,
  request: RequestReport,
  signal: AbortSignal,
  onJudging: () => void,
): Promise<ReportView> {
  const deadline = new AbortController();
  const timer = setTimeout(
    () => deadline.abort(new Error("Reading your answers took longer than three minutes.")),
    180_000,
  );
  const pending = AbortSignal.any([signal, deadline.signal]);
  try {
    pending.throwIfAborted();
    let reply = await request(id, pending);
    pending.throwIfAborted();
    while (reply.state === "judging") {
      onJudging();
      await waitForNextRead(pending);
      pending.throwIfAborted();
      reply = await report(id, pending);
      pending.throwIfAborted();
    }
    return reportView(reply);
  } finally {
    clearTimeout(timer);
  }
}
