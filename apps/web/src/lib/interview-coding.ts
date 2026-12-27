// Types mirrored by hand from packages/interview/coding/contracts.py, plus the
// fetchers and small rules of the coding page. Change both files together.

export type Language = "python" | "javascript";
export type RunnerName = "docker" | "local";
export type RunMode = "run" | "submit";
export type ProblemDifficulty = "easy" | "medium" | "hard";

export const MAX_CODE_BYTES = 64 * 1024;
export const WALL_TIMEOUT_S = 10;

export interface CaseSpec {
  name: string;
  args: unknown[];
  expected: unknown;
}

export interface CaseResult {
  name: string;
  passed: boolean;
  /** Absent on a submit: the API reports only which tests passed. */
  message?: string;
}

export interface RunResult {
  stdout: string;
  stderr: string;
  exit_code: number | null;
  timed_out: boolean;
  truncated: boolean;
  runner: RunnerName;
  duration_ms: number;
  /** Absent when the run had no problem, so no tests. */
  tests?: CaseResult[] | null;
}

export interface ProblemSummary {
  id: string;
  title: string;
  difficulty: ProblemDifficulty;
  category?: string | null;
  topics: string[];
}

export interface ProblemOut extends ProblemSummary {
  statement: string;
  entrypoint: string;
  signatures: Record<Language, string>;
  visible_tests: CaseSpec[];
}

export interface RunRequest {
  language: Language;
  code: string;
  stdin?: string;
  problem_id: string | null;
  mode: RunMode;
  /** null means the server's CODING_RUNNER. */
  runner: RunnerName | null;
}

export interface RunnerStatus {
  name: RunnerName;
  available: boolean;
  reason: string;
  default: boolean;
}

export interface RunnersOut {
  runners: RunnerStatus[];
}

export interface AttemptOut {
  id: string;
  problem_id: string | null;
  language: Language;
  mode: RunMode;
  runner: RunnerName;
  passed: number | null;
  total: number | null;
  created_at: string;
}

export const LANGUAGES: readonly Language[] = ["python", "javascript"];
export const LANGUAGE_LABELS: Record<Language, string> = {
  python: "Python",
  javascript: "JavaScript",
};
export const PROBLEM_DIFFICULTIES: readonly ProblemDifficulty[] = ["easy", "medium", "hard"];
export const PROBLEM_DIFFICULTY_LABELS: Record<ProblemDifficulty, string> = {
  easy: "Easy",
  medium: "Medium",
  hard: "Hard",
};
export const RUNNER_LABELS: Record<RunnerName, { label: string; detail: string }> = {
  docker: {
    label: "Docker",
    detail: "Runs in a container with no network. Memory (256 MiB) and disk (64 MiB) are hard limits.",
  },
  local: {
    label: "Local",
    detail:
      "Runs as you, on this Mac. Reads are denied by default; memory (256 MiB) and disk " +
      "(64 MiB) are checked every 50 ms, not hard limits.",
  },
};

/** Unsaved code by problem and language, so a switch never loses work. */
export type Drafts = Readonly<Record<string, string>>;

export function draftKey(problemId: string, language: Language): string {
  return `${problemId}:${language}`;
}

export function withDraft(drafts: Drafts, problemId: string, language: Language, code: string): Drafts {
  return { ...drafts, [draftKey(problemId, language)]: code };
}

export function codeFor(drafts: Drafts, problem: ProblemOut, language: Language): string {
  return drafts[draftKey(problem.id, language)] ?? problem.signatures[language];
}

/** The chosen runner, else the default, even when it is down: there is no fallback. */
export function selectedRunner(
  runners: readonly RunnerStatus[],
  chosen: RunnerName | null,
): RunnerStatus | undefined {
  return runners.find((runner) => (chosen ? runner.name === chosen : runner.default));
}

/** Why the code cannot run now, or null when it can. */
export function runBlocker(code: string, runner: RunnerStatus | undefined): string | null {
  if (!runner) return "Choose a runner first.";
  if (!runner.available) {
    return `The ${RUNNER_LABELS[runner.name].label} runner is unavailable: ${runner.reason || "no reason given"}`;
  }
  if (!code.trim()) return "Write some code first.";
  if (new TextEncoder().encode(code).length > MAX_CODE_BYTES) {
    return `The code is over the ${MAX_CODE_BYTES / 1024} KiB limit.`;
  }
  return null;
}

export function outcomeOf(result: RunResult): { ok: boolean; text: string } {
  if (result.timed_out) return { ok: false, text: `Stopped after ${WALL_TIMEOUT_S} seconds` };
  const cleanExit = result.exit_code === 0;
  if (result.tests?.length) {
    const total = result.tests.length;
    const passed = result.tests.filter((test) => test.passed).length;
    return {
      ok: cleanExit && passed === total,
      text: `${passed} of ${total} ${total === 1 ? "test" : "tests"} passed`,
    };
  }
  if (cleanExit) return { ok: true, text: "Finished" };
  return {
    ok: false,
    text: result.exit_code === null ? "Stopped before it finished" : `Exited with code ${result.exit_code}`,
  };
}

export class CodingApiError extends Error {
  status: number;
  code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = "CodingApiError";
    this.status = status;
    this.code = code;
  }
}

async function codingFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/interview/coding${path}`, { cache: "no-store", ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const code = typeof body?.error?.code === "string" ? body.error.code : null;
    const message = typeof body?.error?.message === "string" ? body.error.message : "";
    throw new CodingApiError(message || `Request failed (${res.status})`, res.status, code);
  }
  return body as T;
}

export function fetchProblems(signal?: AbortSignal): Promise<ProblemOut[]> {
  return codingFetch<ProblemOut[]>("/problems", { signal });
}

export function fetchProblem(id: string, signal?: AbortSignal): Promise<ProblemOut> {
  return codingFetch<ProblemOut>(`/problems/${encodeURIComponent(id)}`, { signal });
}

export function fetchRunners(signal?: AbortSignal): Promise<RunnersOut> {
  return codingFetch<RunnersOut>("/runners", { signal });
}

export function fetchAttempts(problemId: string, signal?: AbortSignal): Promise<AttemptOut[]> {
  return codingFetch<AttemptOut[]>(`/attempts?problem_id=${encodeURIComponent(problemId)}`, { signal });
}

export function runCode(request: RunRequest): Promise<RunResult> {
  return codingFetch<RunResult>("/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
}
