/**
 * Saved evidence first, then the live refresh: the rules the Studio page
 * follows, kept free of React and of runtime imports so Node can test them.
 */

import type { StudioPreview, StudioRequest } from "./studio-api.ts";

/** Whether this request reaches GitHub or a model. */
export function wantsLive(body: StudioRequest): boolean {
  return Boolean(body.live_projects || body.live_code || body.use_model || body.editorial);
}

/** The same request answered from this computer alone. */
export function savedRequest(body: StudioRequest): StudioRequest {
  return {
    ...withoutEditorial(body),
    live_projects: false,
    live_code: false,
    use_model: false,
  };
}

function withoutEditorial(body: StudioRequest): StudioRequest {
  const rest = { ...body };
  delete rest.editorial;
  delete rest.writing_sample;
  delete rest.locked_sections;
  return rest;
}

/** Two requests with one key ask for the same draft. */
export function requestKey(body: StudioRequest): string {
  return JSON.stringify(body);
}

type CheckResult = Pick<StudioPreview, "evidence_state" | "code_review">;

/** A live check that brought nothing back: no repository, or no code finding. */
export function isEmptyCheck({ evidence_state, code_review }: CheckResult): boolean {
  return evidence_state === "unchecked" || code_review?.findings.length === 0;
}

export type Verdict = "apply" | "offer" | "drop";

/**
 * What to do with an answer that has just arrived.
 *
 * `drop` when the owner has changed the job or a choice since it was asked
 * for, even if they changed it back: changes are counted, never compared.
 * `offer`, for the owner to take or leave, when it would replace their work,
 * or when it would replace a draft although its live check brought nothing back.
 */
export function verdictOn(arrival: {
  askedAt: number;
  choicesNow: number;
  hasDraft: boolean;
  hasOwnerWork: boolean;
  isEmptyCheck: boolean;
}): Verdict {
  if (arrival.askedAt !== arrival.choicesNow) return "drop";
  if (!arrival.hasDraft) return "apply";
  if (arrival.hasOwnerWork || arrival.isEmptyCheck) return "offer";
  return "apply";
}

const HOUR_MS = 3_600_000;
const DAY_HOURS = 24;

/** "3 days ago". Null when the time is missing or unreadable. */
export function savedAge(savedAt: string | null | undefined, now: number): string | null {
  const then = savedAt ? Date.parse(savedAt) : Number.NaN;
  if (Number.isNaN(then)) return null;
  const hours = Math.floor(Math.max(0, now - then) / HOUR_MS);
  if (hours < 1) return "less than an hour ago";
  const [count, unit] =
    hours < DAY_HOURS ? [hours, "hour"] : [Math.floor(hours / DAY_HOURS), "day"];
  return `${count} ${unit}${count === 1 ? "" : "s"} ago`;
}

/** One line on what the draft's project evidence rests on. */
export function evidenceLine(
  { evidence_state, code_review }: CheckResult,
  age: string | null,
): string {
  if (code_review) return "Live code search. Its findings and limits are listed below.";
  switch (evidence_state) {
    case "checked":
      return "Checked live for this draft. File coverage is listed with the projects.";
    case "partial":
      return "Partly checked live. What could not be read is listed with the projects.";
    case "unchecked":
      return "The live check reached no repository. Nothing here was checked live.";
    default:
      return age
        ? `Saved evidence, synced ${age}. Not checked live.`
        : "Saved evidence. Not checked live.";
  }
}

export interface Destination {
  to: string;
  what: string;
}

const GITHUB = "GitHub (api.github.com)";
const CODE_SEARCH: Destination = {
  to: GITHUB,
  what: "the names of the repositories it reads, private ones too if this computer has a GitHub token, and a search word for a skill the job asks for.",
};

/**
 * Where saving a draft sends something. `draft` is the request the draft was
 * made from: the API checks its evidence again whatever is chosen by now.
 */
export function saveDestinations(
  draft: StudioRequest,
  { projects, approvals }: { projects: number; approvals: number },
): Destination[] {
  if (draft.live_code) return approvals > 0 ? [CODE_SEARCH] : [];
  if (!draft.live_projects || projects === 0) return [];
  return [{ to: GITHUB, what: "the names of the projects in this draft." }];
}

/** Where a request sends something, and what. Empty when nothing leaves. */
export function destinations(body: StudioRequest): Destination[] {
  const github: Destination[] = body.live_code
    ? [CODE_SEARCH]
    : body.live_projects
      ? [{
          to: GITHUB,
          what: "the names of up to 20 of your public projects that are not forks. The job description is not sent.",
        }]
      : [];
  const sent = [...(body.use_model ? [forTerms(body)] : []), ...(body.editorial ? [forWording(body)] : [])];
  if (sent.length === 0) return github;
  return [
    ...github,
    {
      to:
        body.model_provider === "kaggle"
          ? "Your Kaggle GPU"
          : "The model set for tailoring, which may be a cloud service",
      what: sent.join(" "),
    },
  ];
}

function forTerms(body: StudioRequest): string {
  const bullets = "résumé bullets that can gain a term, with the evidence for it";
  return body.live_code || body.locked_sections?.includes("projects")
    ? `${bullets}.`
    : `${bullets}; the job description; and the descriptions of the chosen projects that are public and not forks.`;
}

function forWording(body: StudioRequest): string {
  const sample = body.writing_sample ? ", and your writing sample with each" : "";
  return `Up to 8 résumé bullets to reword, one at a time, with the job’s terms each can back${sample}.`;
}
