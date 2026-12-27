/**
 * The Interview Companion's API, mirrored by hand from
 * `packages/interview/companion/contracts.py`. Nothing here is written to
 * browser storage: an unsaved session lives in the API's memory.
 */

import { apiUrl } from "./api-url.ts";

export type CompanionSessionState = "active" | "paused" | "stopped";
export type CompanionAction = "pause" | "resume" | "stop";
export type QuestionOrigin = "typed" | "audio";
export type StarPartName = "situation" | "task" | "action" | "result";

export interface ReadinessItem {
  key: "resume" | "job_description" | "company" | "prep_plan" | "projects" | "profile_answers";
  label: string;
  ready: boolean;
  detail: string;
}

export interface CompanionContext {
  application_id: string;
  company: string;
  role: string;
  resume: string;
  items: ReadinessItem[];
}

export interface CompanionReadiness extends CompanionContext {
  /** Empty when the application records which résumé was submitted. */
  resumes: { id: string; version: number; created_at: string }[];
  plans: { id: string; created_at: string }[];
}

export interface RecordSource {
  id: string;
  reference: string;
  quote: string;
  url: string | null;
}

export interface OutlinePoint {
  lead: string;
  source_id: string | null;
}

export interface Suggestion {
  kind: "evidence" | "star" | "fit" | "ask" | "protected" | "unknown";
  outline: OutlinePoint[];
  star: (OutlinePoint & { part: StarPartName })[];
  protected: { label: string; value: string; url: string }[];
  sources: RecordSource[];
  beside: { kind: "posting" | "research" | "notes"; reference: string; quote: string; url: string | null }[];
  /** Prompts for what only the owner can say. Never a statement about them. */
  fill: string[];
  unknown: string[];
  followups: string[];
  ask_back: string | null;
}

export interface CompanionQuestion {
  seq: number;
  text: string;
  origin: QuestionOrigin;
  suggestion: Suggestion;
}

export interface CompanionView {
  id: string;
  state: CompanionSessionState;
  saved: boolean;
  context: CompanionContext;
  notes: string;
  questions: CompanionQuestion[];
  created_at: string;
  stopped_at: string | null;
}

export interface CompanionSummary {
  id: string;
  state: CompanionSessionState;
  company: string;
  role: string;
  questions: number;
  created_at: string;
}

export interface CompanionList {
  unsaved: CompanionSummary[];
  saved: CompanionSummary[];
}

export interface CompanionCreate {
  application_id: string;
  plan_id: string | null;
  resume_id: string | null;
  notes: string;
  consent: true;
}

export interface ApplicationOption {
  id: string;
  label: string;
}

/** The server's own limits (`contracts.py`). */
export const MAX_NOTES_CHARS = 6000;
export const MAX_QUESTION_CHARS = 2000;

export class CompanionApiError extends Error {
  readonly status: number;
  readonly code: string | null;

  constructor(message: string, status: number, code: string | null) {
    super(message);
    this.name = "CompanionApiError";
    this.status = status;
    this.code = code;
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(apiUrl(`/interview/companion${path}`), { cache: "no-store", ...init });
  if (response.status === 204) return undefined as T;
  const body = (await response.json().catch(() => null)) as
    | { error?: { code?: unknown; message?: unknown } }
    | null;
  if (!response.ok) {
    const { code, message } = body?.error ?? {};
    throw new CompanionApiError(
      typeof message === "string" && message ? message : `Request failed (${response.status}).`,
      response.status,
      typeof code === "string" ? code : null,
    );
  }
  return body as T;
}

const withBody = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const sessionPath = (id: string) => `/sessions/${encodeURIComponent(id)}`;

export function fetchCompanionReadiness(
  choice: { applicationId: string; planId: string; resumeId: string },
  signal?: AbortSignal,
): Promise<CompanionReadiness> {
  const query = new URLSearchParams({ application_id: choice.applicationId });
  if (choice.planId) query.set("plan_id", choice.planId);
  if (choice.resumeId) query.set("resume_id", choice.resumeId);
  return call(`/readiness?${query}`, { signal });
}

export const startCompanion = (body: CompanionCreate): Promise<CompanionView> =>
  call("/sessions", withBody("POST", body));

export const listCompanions = (): Promise<CompanionList> => call("/sessions");

export const fetchCompanion = (id: string): Promise<CompanionView> => call(sessionPath(id));

export const actOnCompanion = (id: string, action: CompanionAction): Promise<CompanionView> =>
  call(`${sessionPath(id)}/${action}`, { method: "POST" });

export const saveCompanion = (id: string): Promise<CompanionView> =>
  call(`${sessionPath(id)}/save`, { method: "POST" });

export const deleteCompanion = (id: string): Promise<void> =>
  call(sessionPath(id), { method: "DELETE" });

export const askCompanion = (
  id: string,
  seq: number,
  question: { text: string; origin: QuestionOrigin },
  signal: AbortSignal,
): Promise<CompanionQuestion> =>
  call(`${sessionPath(id)}/questions/${seq}`, { ...withBody("PUT", question), signal });

export interface SpeechStatus {
  model: string;
  /** Whether this Mac has the model's files. They are never downloaded from here. */
  installed: boolean;
}

const audioPath = (id: string, utterance: string) =>
  `${sessionPath(id)}/audio/${encodeURIComponent(utterance)}`;

export const fetchCompanionSpeech = (id: string, signal: AbortSignal): Promise<SpeechStatus> =>
  call(`${sessionPath(id)}/audio`, { signal });

export const loadCompanionSpeech = (id: string, signal: AbortSignal): Promise<void> =>
  call(`${sessionPath(id)}/audio/load`, { method: "POST", signal });

/** Send one chunk of 16 kHz PCM to this Mac's API, and read the utterance's words so far. */
export const hearCompanion = (
  id: string,
  utterance: string,
  seq: number,
  pcm: Uint8Array<ArrayBuffer>,
  signal: AbortSignal,
): Promise<{ seq: number; text: string }> =>
  call(`${audioPath(id, utterance)}?seq=${seq}`, {
    method: "PUT",
    headers: { "Content-Type": "application/octet-stream" },
    body: pcm,
    signal,
  });

/** `keepalive`, so that it still goes out while the page is being left. */
export const dropCompanionSound = (id: string, utterance: string): Promise<void> =>
  call(audioPath(id, utterance), { method: "DELETE", keepalive: true });

/** The owner's applications, named by the page they were made on. */
export async function fetchApplicationOptions(signal?: AbortSignal): Promise<ApplicationOption[]> {
  const response = await fetch(apiUrl("/applications"), { cache: "no-store", signal });
  if (!response.ok) throw new Error("Could not load your applications.");
  const rows = (await response.json()) as { id: string; url: string }[];
  return rows.map((row) => ({ id: row.id, label: applicationLabel(row.url) }));
}

function applicationLabel(url: string): string {
  try {
    const { hostname, pathname } = new URL(url);
    return [hostname, ...pathname.split("/").filter(Boolean).slice(-2)].join(" / ");
  } catch {
    return url;
  }
}
