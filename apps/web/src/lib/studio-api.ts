/**
 * The Resume Studio's calls and shapes: `apps/api/routers/resume_studio.py`
 * and the evidence routes in `apps/api/routers/profiles.py`.
 *
 * Browser calls go through the same-origin `/api` proxy (`request`), which
 * keeps the API loopback-only.
 */

import { request, type Resume } from "@/lib/api";
import type { Layout } from "@/lib/studio-layout";

/** How many stored jobs one search lists. */
const JOBS_SHOWN = 8;

export type RoleTrack =
  | "swe"
  | "fullstack"
  | "data_ml"
  | "ai_agentic"
  | "cloud_devops"
  | "fde_harness";

export const ROLE_TRACKS: { value: RoleTrack; label: string }[] = [
  { value: "swe", label: "SWE" },
  { value: "fullstack", label: "Full-Stack" },
  { value: "data_ml", label: "Data / ML" },
  { value: "ai_agentic", label: "AI / Agentic" },
  { value: "cloud_devops", label: "Cloud / DevOps" },
  { value: "fde_harness", label: "FDE / Harness" },
];

export interface Internship {
  id?: string;
  company: string;
  role: string;
  location: string | null;
  started: string;
  ended: string | null;
  stack: string[];
  bullets: string[];
  verified: boolean;
}

export interface Certification {
  id?: string;
  name: string;
  issuer: string;
  issued: string | null;
  expires: string | null;
  credential_id: string | null;
  skills: string[];
  verified: boolean;
}

export interface Evidence {
  candidate_id: string;
  internships: Internship[];
  certifications: Certification[];
}

export type LockableSection = "experience" | "projects";

/** One stored job a search found. */
export interface FoundJob {
  posting_id: string;
  title: string | null;
  company: string | null;
  location: string | null;
  has_description: boolean;
}

/** A stored job a draft is written for. `description` is null when its text was never read. */
export interface StudioJob {
  posting_id: string;
  title: string | null;
  company: string | null;
  description: string | null;
}

export interface StudioRequest {
  /** The stored job's own title. The API reads the kind of role from it. */
  job_title?: string | null;
  candidate_id: string;
  profile_id: string | null;
  base_resume_id: string | null;
  job_description: string;
  role_track: RoleTrack;
  selected_project_ids: string[] | null;
  selected_certification_ids: string[] | null;
  include_internships: boolean;
  use_model: boolean;
  live_projects?: boolean;
  live_code?: boolean;
  model_provider?: "configured" | "kaggle";
  replace_source_projects?: boolean;
  /** These three are sent only with editorial mode on. */
  editorial?: boolean;
  writing_sample?: string;
  locked_sections?: LockableSection[];
}

export interface StudioTarget {
  term: string;
  evidence: string;
  kind: "bullet" | "practice" | "repository";
}

export interface StudioBullet {
  ref: string;
  original: string;
  tailored: string;
  /** `edited`: reworded by editorial mode, and saved as a line change. */
  status: "kept" | "rewritten" | "edited" | "refused" | "provider failed" | "not asked";
  reason: string | null;
  targets: StudioTarget[];
}

export interface StudioLine {
  text: string;
  origin: "resume" | "internship" | "certification" | "rewrite";
  label: string;
  original: string | null;
  /** What to call this line when asking to change it. Null when it may not be. */
  line_id?: string | null;
}

export type LineAction = "clearer" | "shorter" | "stronger" | "add_term" | "custom";

export interface LineRequest {
  candidate_id: string;
  profile_id: string | null;
  base_resume_id: string;
  job_description: string;
  selected_certification_ids: string[] | null;
  include_internships: boolean;
  live_code: boolean;
  model_provider: "configured" | "kaggle";
  ask: { line_id: string; current: string; action: LineAction; instruction: string };
  rewrite: { original: string; tailored: string } | null;
}

/** One proposed line. `proposed` is null when no safe change was found. */
export interface LineProposal {
  line_id: string;
  original: string;
  current: string;
  proposed: string | null;
  reason: string;
  sources: StudioSource[];
  unsupported: string[];
  /** Every provider the line went to, in order. */
  sent_to: string[];
}

/** A proposal the owner took. */
export interface LineEdit {
  line_id: string;
  original: string;
  tailored: string;
  answered_by: string | null;
  /** The line this took the place of, and the change that had made it. Never sent. */
  before?: { text: string; edit: LineEdit | null };
}

export interface StudioAts {
  parse: number;
  keywords: number;
  overall: number;
  supported: string[];
  missing: string[];
  findings: string[];
  /**
   * The terms above that are skills the posting asks for by name. Absent from
   * an API older than these fields, which the readout treats as none named.
   */
  skills_supported?: string[];
  skills_missing?: string[];
}

export interface StudioProject {
  id: string;
  name: string;
  is_private: boolean;
  score: number;
  matched_terms: string[];
  chosen: boolean;
  held_back: string;
  original_description: string;
  tailored_description: string;
  rewrite_status: string;
  rewrite_reason: string | null;
}

export interface StudioContact {
  name: string | null;
  email: string | null;
  phone: string | null;
  links: string[];
}

export interface StudioCodeApproval {
  finding_id: string;
  entry: string | null;
  wording: string;
  contribution_confirmed: true;
}

export interface StudioCodeReview {
  requirements: {
    skill: string;
    label: string;
    demand: string;
    quote: string;
    option: boolean;
    resume_sources: string[];
    finding_ids: string[];
    status: string;
  }[];
  context: { quote: string; kind: string; demand: string | null; related_skills: string[] }[];
  findings: {
    id: string;
    repository_name: string;
    full_name: string;
    is_private: boolean;
    path: string;
    start_line: number;
    end_line: number;
    commit_sha: string;
    permalink: string | null;
    explanation: string;
    classification: string;
    verification_status: string;
  }[];
  limitations: string[];
  suggestions: {
    finding_id: string;
    project_name: string;
    entry: string | null;
    wording: string[];
  }[];
}

export interface StudioSource {
  kind: "resume_entry" | "shared_section" | "project_metadata" | "repo_evidence";
  ref: string;
  excerpt: string;
}

export interface StudioPlanNeed {
  term: string;
  required: boolean;
  status: string;
  sources: StudioSource[];
  /** The other choices when the posting takes any one of several. */
  or_any: string[];
}

/** What to put first for the posting. Read before any word was changed. */
export interface StudioPlan {
  /** The kind of role the title names. Null when it names none we know. */
  role: string | null;
  top_needs: StudioPlanNeed[];
  projects: { name: string; serves: string[]; source: StudioSource }[];
  lead_with: { line_id: string; section: string; text: string; serves: string[] }[];
  /** What a recruiter may question, most telling first. */
  concerns: string[];
  gaps: string[];
  unknowns: string[];
}

export interface StudioPreview {
  role_track: RoleTrack;
  role_label: string;
  base_resume_id: string;
  base_version: number;
  contact: StudioContact;
  sections: Record<string, string[]>;
  lines: Record<string, StudioLine[]>;
  html: string;
  bullets: StudioBullet[];
  terms: { term: string; status: string; sources: string[] }[];
  projects: StudioProject[];
  ats_before: StudioAts;
  ats_after: StudioAts;
  added: string[];
  skipped: string[];
  tailored_by: string | null;
  calls: number;
  project_evidence: string;
  /** What the live project check reached. Null for live code: see `code_review`. */
  evidence_state?: "saved" | "checked" | "partial" | "unchecked" | null;
  /** When the oldest chosen project was last synced; null for a live draft. */
  evidence_saved_at?: string | null;
  code_review?: StudioCodeReview | null;
  plan?: StudioPlan | null;
}

export interface StudioSave {
  candidate_id: string;
  /** The stored job it was written for: it names the file. */
  posting_id?: string | null;
  profile_id: string | null;
  base_resume_id: string;
  role_track: RoleTrack;
  selected_project_ids: string[];
  code_approvals?: StudioCodeApproval[];
  job_description?: string;
  project_rewrites?: { project_id: string; original: string; tailored: string }[];
  live_projects?: boolean;
  live_code?: boolean;
  selected_certification_ids: string[] | null;
  include_internships: boolean;
  contact: StudioContact;
  sections: Record<string, string[]>;
  rewrites: { original: string; tailored: string }[];
  /** One-line changes the owner took. The API judges each again. */
  line_edits?: { line_id: string; original: string; tailored: string }[];
  owner_edits: string[];
  tailored_by: string | null;
  /** The layout of this version's file. Null follows the `RESUME_LAYOUT` setting. */
  layout: Layout | null;
  adopt: boolean;
}

export const studioApi = {
  job: (postingId: string) =>
    request<StudioJob>(`/postings/${encodeURIComponent(postingId)}/description`),
  findJobs: (words: string) =>
    request<FoundJob[]>(
      `/matches/find?${new URLSearchParams({ q: words, limit: String(JOBS_SHOWN) })}`,
    ),
  evidence: (profileId: string) =>
    request<Evidence>(`/profiles/${profileId}/evidence`),
  saveEvidence: (
    profileId: string,
    body: { internships: Internship[]; certifications: Certification[] },
  ) =>
    request<Evidence>(`/profiles/${profileId}/evidence`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  synthesize: (body: StudioRequest, signal?: AbortSignal) =>
    request<StudioPreview>("/resumes/synthesize", {
      method: "POST",
      signal,
      body: JSON.stringify(body),
    }),
  changeLine: (body: LineRequest, signal?: AbortSignal) =>
    request<LineProposal>("/resumes/synthesize/line", {
      method: "POST",
      signal,
      body: JSON.stringify(body),
    }),
  save: (body: StudioSave) =>
    request<{ resume: Resume; adopted: boolean; layout?: Layout }>("/resumes/synthesize/save", {
      method: "POST",
      body: JSON.stringify(body),
    }),
};

/** Comma-separated text to a clean list, and back. */
export function splitList(text: string): string[] {
  return text
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

export function percent(value: number): string {
  return `${Math.round(value * 100)}%`;
}
