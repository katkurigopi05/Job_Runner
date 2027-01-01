import { API, apiUrl } from "@/lib/api-url";
import type { PdfStyle, PdfStyleState } from "@/lib/pdf-style";
import type { ResumeFinding, ResumeInsights } from "@/lib/resume-insights";

/**
 * Shared client for the FastAPI app.
 *
 * Server calls use the loopback API; browser calls use the same-origin Next
 * proxy. The API refuses non-loopback callers.
 */

/**
 * Where the API lives, for the one case the browser must call it directly.
 *
 * Downloads are that case: streaming a PDF through the Next server to hand
 * it back unchanged would buy nothing, and the browser is already on
 * loopback so the API accepts it.
 */
export const API_BASE = API;

export async function assistantDefault(): Promise<"ollama" | "kaggle"> {
  try {
    return (await request<{ provider: "ollama" | "kaggle" }>("/chat/defaults")).provider;
  } catch {
    return "ollama";
  }
}

export type ApplicationStatus =
  | "queued"
  | "running"
  | "needs_review"
  | "needs_otp"
  | "submitted"
  | "failed";

export type FailureReason =
  | "job_closed"
  | "unsupported_site"
  | "incomplete_candidate"
  | "manual_completion_required"
  | "rejected_at_review"
  | "site_error";

export type TailorMode = "rewrite" | "targeted";

/** One question the agent could not answer. The text is the employer's. */
export interface UnansweredQuestion {
  key?: string;
  question: string;
  kind?: string;
  required?: boolean;
  options?: { label: string; value: string }[] | null;
}

export interface FilledField {
  key?: string;
  label?: string;
  value?: unknown;
}

export interface ResumeChange {
  original: string;
  tailored: string;
  inline_html?: string;
  /** What the résumé does not back, kept because the fabrication guard was off. */
  unverified?: string[];
  /** Why the guard refused this wording, when Qwen4 read it as the same facts and it was kept. */
  cleared_reason?: string | null;
}

/** What tailoring changed, shown before the owner approves. §2.1. */
export interface RecruiterChange {
  before: number;
  after: number;
  shortlist_before: string;
  shortlist_after: string;
  scan_after: number;
  qualification_after: number;
  credibility_after: number;
  technical_after: number;
  findings: string[];
}

export interface ResumeDiff {
  grounding?: Array<{
    source_fact_ids: string[];
    original_text: string;
    tailored_text: string;
    violations: { code: string; message: string }[];
  }>;
  /**
   * Optional because the reuse paths genuinely have none of it. When an
   * overnight batch or the tailoring cache already wrote this document, the
   * apply run attaches it without rewriting anything, and the payload is a
   * `reused` marker and the model that wrote it. The old required typing said
   * otherwise and `ResumeDiffView` believed it, mapping over an undefined
   * `changes`.
   */
  changed?: number;
  unchanged?: number;
  /** Rewrites the fabrication guard refused and replaced with the original. */
  rejected?: number;
  /**
   * Bullets the model never answered — a transport error, an empty completion,
   * a spent allowance.
   *
   * Apart from `rejected` deliberately. One says what the model tried to write,
   * the other says the network failed, and adding them together makes a
   * provider that was down look like one that kept trying to invent.
   */
  provider_failures?: number;
  /**
   * How an ATS reads the résumé, before and after this run, against this
   * posting. Absent when the run had no posting text to score against, and on
   * every diff written before the field existed.
   *
   * Both halves are carried rather than one combined number. They fail
   * independently: a run that raises keyword coverage while lowering the parse
   * score has made the document worse in the way that matters most, because a
   * résumé an ATS cannot segment is a row of empty columns.
   */
  ats?: {
    parse_before: number;
    parse_after: number;
    keywords_before: number;
    keywords_after: number;
    /** Posting terms the tailored résumé now matches and the source did not. */
    gained: string[];
    /**
     * Terms the posting asks for that the résumé still cannot back. Not a
     * to-do list — writing one in would be fabrication under §2.1.
     */
    still_missing: string[];
    /**
     * Share of the skills the posting asks for by name that the résumé backs.
     * Null when it names none; absent on every diff written before the field.
     */
    skills_before?: number | null;
    skills_after?: number | null;
    /** Named skills the tailored résumé still does not back. */
    skills_missing?: string[];
  } | null;
  /**
   * What a person is likely to make of the résumé, before and after.
   *
   * Beside `ats` rather than folded into it: they answer different questions
   * and can move in opposite directions. A rewrite that packs the posting's
   * vocabulary into every bullet raises keyword coverage and lowers this, and
   * one number would hide the trade the owner most needs to see.
   *
   * Absent on every diff written before the field existed.
   */
  recruiter?: RecruiterChange | null;
  unified?: string;
  changes?: ResumeChange[];
  /** This run attached an already-tailored résumé rather than writing one. */
  reused?: boolean;
  /**
   * The owner fixed the document after tailoring wrote it — `owner_edit` for a
   * hand edit, `comparison` for a pick from the model comparison.
   *
   * Set means the changes below describe the résumé this one was *derived
   * from*, not the file that will be uploaded. Rendering the diff without
   * saying so would repeat the §15 failure in miniature: a review screen
   * describing a document other than the one being sent.
   */
  owner_pinned?: string | null;
  /**
   * Which model wrote the document: "gemini", or "ollama:llama3.1" when §7's
   * fallback answered after the remote allowance ran out. Null or absent means
   * unrecorded — a résumé tailored before the column existed — never a guess.
   */
  answered_by?: string | null;
  /** Tailoring mode used: "rewrite" or "targeted". */
  mode?: TailorMode;
  /** Terms actually gained in this revision pass. */
  gained?: string[];
  /** Project titles in the order this résumé shows them. Empty when it is the source's own. */
  project_order?: string[];
  /** Why the projects are in the source's own order although another was asked for. */
  project_order_note?: string | null;
  /** Refusal reasons encountered during targeted revision. */
  refusals?: string[];
  /** PDF extraction check results. */
  pdf_check?: {
    ok: boolean;
    missing_terms?: string[];
    missing_figures?: string[];
    missing_technologies?: string[];
    parse_findings?: string[];
    layout_findings?: string[];
  } | null;
  /** Whether the tailored résumé was attached to the application. */
  attached?: boolean;
  /** Observable reason why the base résumé was used instead. */
  fallback_reason?: string | null;
  /** Summary or status message (such as "no supported keyword gain available"). */
  message?: string | null;
  /** Explicit statement that heuristic scores do not predict hiring success. */
  heuristic_notice?: string | null;
}

/**
 * One model's attempt at the same posting, for the comparison view.
 *
 * `requested` and `answered_by` are separate because §7's fallback answers with
 * the local model when the remote allowance is spent — a column labelled by
 * what was asked for would compare the local model against itself.
 *
 * `error` set means this side could not run: no key, spent quota, provider
 * unreachable. It is rendered rather than dropped; a comparison missing half of
 * itself reads as a verdict on the half that is there.
 */
export interface TailoringCandidate {
  requested: string;
  answered_by?: string | null;
  resume_id?: string | null;
  changed: number;
  unchanged: number;
  rejected: number;
  /** Bullets the model never answered. Never folded into `rejected`. */
  provider_failures?: number;
  unified?: string;
  changes?: ResumeChange[];
  reused?: boolean;
  error?: string | null;
  mode?: TailorMode;
  gained?: string[];
  refusals?: string[];
  pdf_check?: {
    ok: boolean;
    missing_terms?: string[];
    missing_figures?: string[];
    missing_technologies?: string[];
    parse_findings?: string[];
    layout_findings?: string[];
  } | null;
  heuristic_notice?: string | null;
}

/**
 * The letter written for this application, if the form asked for one.
 *
 * `accepted: false` with a `rejected_reason` is a real outcome, not an absence:
 * a letter has no original to fall back to, so the alternative to a bad one is
 * none — and "the guard refused it" has to look different from "never tried".
 */
export interface CoverLetter {
  accepted: boolean;
  rejected_reason?: string | null;
  word_count?: number;
  entities_checked?: number;
  /** Sentences the guard stripped. A letter that survived only by deletion is worth seeing. */
  sentences_dropped?: number;
  /** Which model wrote it — §7's fallback applies here as it does to tailoring. */
  answered_by?: string | null;
  ref?: string | null;
  text?: string | null;
  reused?: boolean;
}

export interface BaseResumeChoice {
  resume_id: string;
  version: number;
  score: number;
  reason: string;
  /** `covered`: how many of the posting's direct requirements that résumé backs. */
  considered?: { version: number; score: number; covered?: number }[];
  /** The posting's direct requirements, and those the chosen résumé does not back. */
  required?: string[];
  missing?: string[];
}

export interface ReviewRecord {
  fill_rate?: number;
  filled?: FilledField[];
  skipped?: FilledField[];
  unanswered?: UnansweredQuestion[];
  screenshot_ref?: string | null;
  resume_diff?: ResumeDiff | null;
  github_code_evidence?: {
    repositories_checked: number;
    implemented_skills: string[];
    limitations: string[];
  };
  /** Which of the owner's résumés this application tailored from, and why. */
  base_resume?: BaseResumeChoice | null;
  /** Present once the owner has asked for a local-vs-cloud comparison. */
  tailoring_comparison?: TailoringCandidate[] | null;
  /** Null when the form never asked for a letter, which most do not. */
  cover_letter?: CoverLetter | null;
  owner_answers?: Record<string, unknown>;
  owner_approved?: boolean;
  reason?: string;
  questions?: string[];
  score?: number | null;
  min_match_score?: number;
  screening?: Screening | null;
  /** §25/§44/§53 — the composite, its band, and what is stopping this going. */
  readiness?: Readiness | null;
  /** Defect #16 — set true when a previous submission attempt is in an uncertain state. */
  submission_uncertain?: boolean;
  attempted_at?: string;
  submission_conflict_application_id?: string;
  submission_conflict_state?: string;
  submission_conflict_by_canonical?: boolean;
  /** Defect #16 — the application this job was already sent through. */
  submission_recorded_application_id?: string;
}

/** One measured axis of readiness. `measured` false means its input was
 *  missing, so it carries no weight and its `finding` says why. */
export interface ReadinessComponent {
  name: string;
  score: number;
  weight: number;
  finding: string;
  measured: boolean;
}

export interface ReadinessBlocker {
  code: string;
  detail: string;
}

/**
 * `score` and `tier` are null when too little was measurable to say — which is
 * a different answer from a low score and is rendered as one. `ready` is false
 * on any blocker regardless of `score`: the gate is a fact about whether the
 * application can be completed, the score is an opinion about how it would land.
 */
export interface Readiness {
  score: number | null;
  tier: string | null;
  ready: boolean;
  components: ReadinessComponent[];
  blockers: ReadinessBlocker[];
  weakest: string | null;
  summary: string;
}

export interface Application {
  id: string;
  candidate_id: string;
  profile_id: string;
  url: string;
  ats: string | null;
  status: ApplicationStatus;
  failure_reason: FailureReason | null;
  review: ReviewRecord | null;
  /** The tailored résumé to be attached. Null means the profile's base goes as-is. */
  tailored_resume_id: string | null;
  /**
   * What the employer's reply said, once one arrived. Distinct from `status`,
   * which tracks our side: an application is `submitted` the moment it is sent
   * and stays there whether the answer is an offer or silence.
   */
  outcome: string | null;
  outcome_at: string | null;
  created_at: string;
  updated_at: string;
  /** What an approval sends back, to say what the owner was shown. Null unless it awaits review. */
  review_fingerprint: string | null;
}

/** An application as the list returns it, with its job's title and score. */
export interface ApplicationListItem extends Application {
  /** Null when the job was never scored for this profile: unknown, not zero. */
  match: { title: string | null; score: number } | null;
}

export interface ApplicationEvent {
  id: string;
  application_id: string;
  type: string;
  payload: Record<string, unknown> | null;
  at: string;
}

export interface Profile {
  id: string;
  candidate_id: string;
  label: string;
  base_resume_id: string | null;
  phone: string | null;
  location: string | null;
  work_auth: string | null;
  needs_sponsorship: boolean | null;
  /**
   * Current work authorization — a *filter*, never typed onto a form.
   * `work_auth` above is the field §2.2 copies verbatim; this one only decides
   * which postings are shown, and null means unstated, which filters nothing.
   */
  citizenship_status:
    | "us_citizen"
    | "permanent_resident"
    | "other_authorized"
    | "not_authorized"
    | null;
  salary_expectation: string | null;
  min_match_score: number;
  auto_submit: boolean;
  /**
   * The rung being applied at. A *filter*: null means "do not filter on
   * level", which is the shipped default.
   */
  target_seniority: string | null;
  /**
   * The most years a posting may demand and still be shown — the owner's
   * bound, not a count of their experience (§1). null filters nothing, and
   * only a demand the posting states as mandatory is ever excluded on.
   */
  max_required_experience_years: number | null;
}

export interface Resume {
  id: string;
  candidate_id: string;
  version: number;
  storage_ref: string;
  is_default: boolean;
  created_at: string;
}

/** One thing about a document's pages worth seeing before it is sent. */
export interface LayoutFinding {
  code: string;
  page: number;
  detail: string;
}

/** How a stored résumé sits on its pages. */
export interface ResumeLayout {
  pages: number;
  /** Printed lines on each page, in order. */
  lines: number[];
  findings: LayoutFinding[];
}

/** What the parser pulled out, so it can be checked before it is trusted. */
export interface ResumeParsed {
  id: string;
  version: number;
  contact: Record<string, unknown>;
  /** Section name to line count. A missing section here is a warning sign. */
  sections: Record<string, number>;
  line_count: number;
  parsed: {
    contact?: Record<string, unknown>;
    preamble?: string[];
    sections?: Record<string, string[]>;
    raw_lines?: string[];
  };
  /** Null when the file is not a PDF or could not be read: not measured. */
  layout?: ResumeLayout | null;
}

export type Classification =
  | "interview"
  | "rejection"
  | "offer"
  | "info_request"
  | "assessment"
  | "acknowledgement"
  | "otp"
  | "needs_review"
  | "noise";

/** A recruiter reply, as received. Subject and body are the sender's words. */
export interface InboundMessage {
  id: string;
  candidate_id: string;
  application_id: string | null;
  from_addr: string;
  subject: string | null;
  body: string | null;
  classification: Classification | null;
  /**
   * "alias" means the +app tag we applied with came back in a header — an
   * exact key. "inferred" means it was matched on sender and content, which
   * is a guess: those never move an application's outcome.
   */
  link_method: "alias" | "inferred" | "unlinked";
  link_confidence: number | null;
  at: string;
}

/** A scored posting, with the breakdown that produced the score. */
/** One thing to do this week. `href` is a page of this site. */
export interface DigestAction {
  kind: string;
  sentence: string;
  count: number;
  why: string;
  href: string;
  link_label: string;
}

/** A week's activity, composed from the funnel and cadence reports. */
export interface Digest {
  window_days: number;
  postings_seen: number;
  applications_created: number;
  applications_submitted: number;
  replies_received: number;
  awaiting_review: number;
  follow_ups_due: number;
  /** Named rather than left as six zeroes: a quiet week usually means the
   *  crawler stopped, not that the market did. */
  quiet_week: boolean;
  /** At most five, soonest first. Empty when nothing needs the owner. */
  actions: DigestAction[];
}

/** Counts, not a page — `GET /matches` caps at 200. */
export interface MatchSummary {
  total: number;
  undecided: number;
  interested: number;
  /** Unchecked career-ops Map leads, in none of the counts above. */
  leads: number;
}

export interface PostingSearch {
  results: { id: string; title: string | null; ats_type: string | null }[];
  total?: number;
}

export type Decision = "interested" | "skipped";

/** What the owner's swipes say the score threshold should be. */
/**
 * One posting offered for grading, with why it was offered.
 *
 * `stream` is the audit trail for sampling bias. A corpus that turns out to be
 * all `uncertain` was drawn from the ranker's own shortlist and carries the
 * weakness `provenance: owner` is meant to have escaped — see
 * packages/matching/active.py.
 */
export interface LabelCandidate {
  posting_id: string;
  title: string | null;
  location: string | null;
  url: string;
  description: string | null;
  first_seen_at: string;
  stream: "uncertain" | "unseen" | "confident";
  /** null means the ranker never scored it. Not the same as zero. */
  score: number | null;
}

export interface LabelSummary {
  profile_id: string;
  profile: string;
  total: number;
  by_grade: Record<string, number>;
  by_stream: Record<string, number>;
  target: number;
  remaining: number;
  usable: boolean;
  notes: string[];
}

/**
 * One posting to grade against one frozen question — Phase 5 of
 * docs/HARNESS_AUDIT_2026-10-15.md, packages/matching/judged.py.
 *
 * Which search mode found it is deliberately absent: a grade given knowing
 * whose answer it is leans toward that mode.
 */
export interface JudgmentCandidate {
  id: string;
  set_version: string;
  question_key: string;
  question: string;
  /** This posting's place among its question's, and how many there are. */
  position: number;
  of: number;
  posting_id: string;
  title: string | null;
  company: string | null;
  location: string | null;
  url: string;
  description: string | null;
  /** The posting's text changed since it was pooled; the grade is of what is shown. */
  changed: boolean;
  closed: boolean;
}

export interface JudgmentSummary {
  set_version: string | null;
  total: number;
  graded: number;
  remaining: number;
  by_grade: Record<string, number>;
  dev: { total: number; graded: number };
  held_out: { total: number; graded: number };
  questions: number;
  questions_done: number;
  notes: string[];
}

export interface Calibration {
  decided: number;
  interested: number;
  skipped: number;
  interested_mean: number | null;
  skipped_mean: number | null;
  separation: number | null;
  suggested_min_score: number | null;
  enough_data: boolean;
}

export interface Match {
  id: string;
  profile_id: string;
  posting_id: string;
  score: number;
  /** `interested`, `skipped`, or null for not yet seen. A verdict on the
   *  posting — never an instruction to apply. */
  decision: Decision | null;
  decided_at: string | null;
  title: string | null;
  /** The company the owner typed when adding the job by hand. Null otherwise. */
  company?: string | null;
  location: string | null;
  url: string;
  ats_type: string | null;
  first_seen_at: string;
  /** When the source says it went up. Null when the board does not say. */
  published_at: string | null;
  /** When its board last listed it. Null when no board was read for it. */
  last_seen_at: string | null;
  /** Hours from publication to us noticing. Null means unmeasurable, not zero. */
  lag_hours: number | null;
  /** The day (YYYY-MM-DD) the posting's own text says applications end. */
  closes_on: string | null;
  closed: boolean;
  /** Known only from the career-ops Map; the API refuses to apply to it. */
  is_lead?: boolean;
  /** Its board failed the last fetch. A failed fetch closes nothing, so the
   *  posting may have closed without this knowing. */
  board_unanswered: boolean;
  /** When that board last answered; null unless `board_unanswered`. */
  board_last_answered_at: string | null;
  title_similarity: number;
  body_similarity: number;
  /** Terms the posting emphasizes and the profile evidences. */
  matched_terms: string[];
  /**
   * What the posting wants that your résumé does not show. The tailorer is
   * forbidden from inventing these, so this is where you decide whether one
   * is true of you and worth writing in.
   */
  missing_terms: string[];
  legitimacy: Legitimacy | null;
  rubric: Rubric | null;
  /** Hard filters that ruled it out — location, seniority, sponsorship. */
  excluded_by: string[];
  /**
   * What the posting says about work authorization, with its own wording as
   * evidence. Always present — `summary` reads "Unknown — verify with
   * employer" when the posting said nothing, because a blank line here would
   * read as "no restrictions", which is a claim no posting made.
   */
  eligibility: Eligibility;
  /**
   * Years of experience the posting demands, and how firmly it asks.
   *
   * `null` when the posting states none, which is most of them. Unlike the
   * authorization line, a silence here is genuinely the absence of a
   * requirement rather than an unanswered question, so it renders as nothing.
   */
  experience: PostingExperience | null;
  /** Pay as the posting states it. Null means not stated — never zero. */
  compensation: Compensation | null;
  /** Skills and education with the line each was read from. Null until extracted. */
  requirements: PostingRequirements | null;
  /** Every listing and every copy of it elsewhere; empty when it stands alone. */
  sources: MatchSource[];
  /** Base score adjusted by explicit ranking preferences; null when there are none. */
  personalized_score: number | null;
  adjustments: RankingAdjustment[];
  /** Where each of the search's keywords matched; empty when it has none. */
  keyword_hits: KeywordHit[];
  /** Display-only source declarations, separate from scores. */
  project_coverage?: { covered: string[]; missing: string[] } | null;
}

/** Where one keyword matched, with the two words either side of it. */
export interface KeywordHit {
  keyword: string;
  field: "title" | "location" | "description";
  before: string;
  match: string;
  after: string;
}

export interface RankingAdjustment {
  kind: string;
  value: string;
  weight: number;
  why: string;
}

export type RankingKind = "company" | "skill" | "title_term" | "location_term" | "remote";

export interface RankingPreference {
  id: string;
  scope: string;
  kind: RankingKind;
  value: string;
  weight: number;
  source: "explicit" | "suggestion";
  note: string | null;
  updated_at: string;
}

export interface RankingSuggestion {
  kind: RankingKind;
  value: string;
  weight: number;
  evidence: string;
}

export interface RankingEvaluation {
  owner_labels: number;
  streams: Record<string, number>;
  held_out: number;
  preferences: number;
  status: "insufficient_labels" | "evaluated" | string;
  message: string;
  k: number;
  learned_model: string;
  base_ndcg: number | null;
  base_interval: number[] | null;
  personalized_ndcg: number | null;
  personalized_interval: number[] | null;
  promotable: boolean;
  blockers: string[];
}

export const SKIP_REASONS = [
  { value: "salary", label: "pay" },
  { value: "location", label: "location" },
  { value: "seniority", label: "level" },
  { value: "skills", label: "skills" },
  { value: "requirements", label: "requirements" },
  { value: "company", label: "company" },
  { value: "role", label: "kind of role" },
  { value: "duplicate", label: "duplicate" },
  { value: "other", label: "other" },
] as const;

export interface MatchSource {
  posting_id: string;
  url: string;
  source: string;
  closed: boolean;
  decision: string | null;
}

export interface Compensation {
  minimum: number | null;
  maximum: number | null;
  currency: string | null;
  /** Null when the posting did not say — not assumed to be annual. */
  period: string | null;
  quote: string | null;
}

export interface SkillEvidence {
  skill: string;
  label: string;
  quote: string;
}

export interface EducationRequirement {
  level: "high_school" | "associate" | "bachelor" | "master" | "phd";
  requirement: "required" | "preferred" | "unclassified";
  equivalent_experience: boolean;
  quote: string;
}

export interface PostingRequirements {
  version: number;
  compensation: Compensation | null;
  skills: {
    required: SkillEvidence[];
    preferred: SkillEvidence[];
    /** Named, but under nothing that says whether it is asked for. */
    unclassified: SkillEvidence[];
  };
  education: EducationRequirement | null;
  /** What the posting did not state: compensation, pay_period, skills, education. */
  unknown: string[];
}

export interface VersionChange {
  field: string;
  before: string | string[] | null;
  after: string | string[] | null;
}

export interface PostingVersionEntry {
  version: number;
  captured_at: string;
  pay: string;
  changes: VersionChange[];
}

/** One listing of a requisition. Grouping never hides a source. */
export interface PostingSource {
  posting_id: string;
  url: string;
  ats_type: string | null;
  source: string;
  title: string | null;
  location: string | null;
  closed: boolean;
  decisions: string[];
  application_statuses: string[];
  evidence: string | null;
  /** The same post under another link. It has no posting of its own to split. */
  is_copy: boolean;
}

export interface PostingHistory {
  posting_id: string;
  title: string | null;
  /** The company the owner typed when adding the job by hand. Null otherwise. */
  company?: string | null;
  canonical_job_id: string | null;
  locked: boolean;
  last_seen_at: string | null;
  sources: PostingSource[];
  versions: PostingVersionEntry[];
}

export interface Contact {
  id: string;
  name: string;
  email: string | null;
  phone: string | null;
  company: string | null;
  role: string | null;
  profile_url: string | null;
  notes: string | null;
  updated_at: string;
}

export interface LinkedContact {
  relationship: "recruiter" | "hiring_manager" | "interviewer" | "referrer" | "other";
  contact: Contact;
}

export interface ChecklistItem {
  text: string;
  done: boolean;
}

export type TaskKind = "interview" | "assessment" | "follow_up" | "prep" | "other";

export interface ApplicationTask {
  id: string;
  application_id: string;
  kind: TaskKind;
  title: string;
  due_at: string | null;
  reminder_at: string | null;
  reminded_at: string | null;
  completed_at: string | null;
  location: string | null;
  notes: string | null;
  checklist: ChecklistItem[];
  /** `inbox` when created from a routed interview or assessment reply. */
  source: "owner" | "inbox";
  created_at: string;
}

export interface UpcomingTask extends ApplicationTask {
  application_url: string;
  overdue: boolean;
}

export interface Tracking {
  contacts: LinkedContact[];
  tasks: ApplicationTask[];
}

/** A saved feed search. Filters only — never read by anything that applies. */
export interface SearchPreference {
  id: string;
  scope: string;
  name: string;
  filters: Record<string, string>;
  updated_at: string;
}

/** One years requirement and the line it was read from. */
export interface YearsDemand {
  years: number;
  /**
   * `mandatory` is the only kind that excludes. `preferred` means the posting
   * itself said the requirement was optional, and `ambiguous` means it sat
   * under no heading that said either way — neither is enough for a hard
   * filter, so both are shown rather than acted on.
   */
  demand: "mandatory" | "preferred" | "ambiguous";
  quote: string;
}

export interface PostingExperience {
  stated: boolean;
  /** The smallest number of years the posting insists on, if it insists. */
  mandatory_minimum: number | null;
  preferred_minimum: number | null;
  summary: string | null;
  demands: YearsDemand[];
}

/**
 * A posting's authorization statements, never an inference from their absence.
 *
 * `unstated` means the posting is silent and `ambiguous` means it said
 * something that does not resolve ("with or without sponsorship"). Neither is
 * permission, and nothing here implies OPT or STEM-OPT acceptance, E-Verify
 * participation, or a history of sponsoring — none of those follow from
 * silence.
 */
export interface Eligibility {
  sponsorship: "available" | "unavailable" | "ambiguous" | "unstated";
  citizenship: "citizens_only" | "citizens_or_residents_only" | "unstated";
  /** Whether the posting resolved either question at all. */
  certain: boolean;
  summary: string;
  /** The posting's own sentences behind each claim. */
  evidence: { claim: string; quote: string }[];
}

/** Whether the posting looks real and open. Never folded into the score. */
export interface Legitimacy {
  /** "unread": the description has not been read yet, and nothing else is wrong. */
  tier: "high_confidence" | "caution" | "suspicious" | "unread";
  signals: LegitimacySignal[];
  /** True of real postings too — contract wording, a benefits mismatch. */
  advisories: LegitimacySignal[];
}

export interface LegitimacySignal {
  name: string;
  weight: "positive" | "neutral" | "concerning";
  finding: string;
}

/** The score broken down. Explains the ranking; does not produce it. */
export interface Rubric {
  overall: number;
  dimensions: RubricDimension[];
  /** The dimension dragging it down — the one worth reading first. */
  weakest: string | null;
}

export interface RubricDimension {
  name: string;
  score: number;
  weight: number;
  finding: string;
}

/** Questions read off the form before anything was answered. */
export interface Screening {
  knock_outs: ScreenedQuestion[];
  cautions: ScreenedQuestion[];
}

export interface ScreenedQuestion {
  key: string;
  label: string;
  reason: string;
  finding: "knock_out" | "caution";
}

/** An imported GitHub repository, as `GET /projects` returns it. */
export interface Project {
  id: string;
  name: string;
  url: string;
  description: string | null;
  language: string | null;
  topics?: string[];
  stars?: number;
  is_fork: boolean;
  is_archived: boolean;
  is_private: boolean;
  include: boolean | null;
  pinned: boolean;
  pushed_at: string | null;
  /** What the repository's own dependency files declare, by résumé name. */
  dependency_technologies: string[];
  /** The résumé Projects entry this repository backs, as the owner linked it. */
  resume_entry: string | null;
  /** Printed as a résumé project; false for a private one not yet included or pinned. */
  resume_listed?: boolean;
}

/** A merged pull request in a repository the owner does not own. To look at only. */
export interface Contribution {
  repository: string;
  url: string;
  title: string;
  merged_at: string;
  files_changed: number;
}

export interface MergedContributions {
  username: string;
  contributions: Contribution[];
  /** How many GitHub found; more than are listed when `complete` is false. */
  found: number;
  complete: boolean;
  read_at: string;
}

/** A résumé's Projects entries, and which repository plainly is which. */
export interface ProjectEntries {
  entries: string[];
  /** Project id to the entry name it matches exactly. A suggestion only. */
  suggestions: Record<string, string>;
}

export interface ProjectSyncResult {
  added: number;
  updated: number;
  total: number;
  dependencies_read: number;
  dependencies_skipped: number;
}

export interface Candidate {
  id: string;
  name: string;
  email: string;
}

/** The posting, as much of it as the handoff screen shows. */
export interface PacketPosting {
  /** The stored job, for writing a résumé from its text. */
  id: string | null;
  title: string | null;
  company: string | null;
  location: string | null;
  url: string | null;
  description: string | null;
}

/** The file to upload, and whether tailoring actually produced it. */
export interface PacketResume {
  resume_id: string;
  download_path: string;
  is_tailored: boolean;
  rewritten_bullets: number;
  rejected_rewrites: number;
}

export interface PacketAnswer {
  question: string;
  value: string;
}

export interface PacketQuestion {
  question: string;
  kind: string | null;
  required: boolean;
}

/**
 * Everything needed to finish one application by hand.
 *
 * Exists because the run stops at the captcha every supported ATS mounts on
 * the apply form. The work up to that point is real, and this is how it gets
 * handed over instead of thrown away.
 */
/**
 * An attempt to send that nobody has vouched for either way: a click whose
 * outcome is unknown, or a legacy run the ledger fenced to be safe. Another
 * application's row blocks the job in any state, so each one stops its job
 * being applied to again until the owner says whether it arrived.
 */
export interface UnsettledSubmission {
  application_id: string;
  application_status: string;
  failure_reason?: string | null;
  url: string;
  company?: string | null;
  title?: string | null;
  /** `attempting`, `uncertain` or `released`. */
  state: string;
  /** `worker`, `owner`, or `legacy` (times approximate). */
  source: string;
  attempted_at?: string | null;
}

export interface ApplicationPacket {
  application_id: string;
  status: ApplicationStatus;
  failure_reason: FailureReason | null;
  ats: string | null;
  apply_url: string;
  posting: PacketPosting | null;
  resume: PacketResume | null;
  answers: PacketAnswer[];
  unanswered: PacketQuestion[];
  screenshot_path: string | null;
  ready_to_submit: boolean;
}

export interface AtsFinding {
  code: string;
  detail: string;
  cost: number;
  line: string | null;
}

/**
 * §23's "before" score for one posting, computed on request.
 *
 * `scored_against_posting` false means the posting carried no description, in
 * which case `keywords` must not be shown — 0 there means "not asked", not
 * "matches nothing".
 */
export interface PostingAts {
  posting_id: string;
  resume_id: string;
  resume_version: number;
  resume_reason: string;
  parse: number;
  keywords: number;
  scored_against_posting: boolean;
  supported: string[];
  missing: string[];
  /** The terms above that are skills the posting requires or prefers by name. */
  skills_supported: string[];
  skills_missing: string[];
  findings: AtsFinding[];
}

export interface CompanySummary {
  id: string;
  name: string;
  domain: string | null;
  careers_url: string | null;
}

export interface CompanyCareers extends CompanySummary {
  correction: {
    id: string;
    candidate_url: string;
    status: "pending" | "verified" | "failed";
    error: { code: string; message: string } | null;
  } | null;
}

export interface CompanyList {
  items: CompanySummary[];
  next_offset: number | null;
}

export type HiddenKind =
  | "place"
  | "sponsorship"
  | "citizenship"
  | "clearance"
  | "level"
  | "experience"
  | "other";

export interface HiddenCount {
  kind: HiddenKind;
  total: number;
  only: number;
}

export interface HiddenPosting {
  title: string | null;
  company: string | null;
  place: string | null;
  url: string;
  reason_kinds: HiddenKind[];
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(typeof message === "string" && message.trim() ? message : `Request failed (HTTP ${status}).`);
  }
}

function companyPath(id: string) {
  if (id === "status" || id === "." || id === "..") {
    throw new ApiError(400, "invalid_company_id", "Invalid company ID.");
  }
  return `/companies/${encodeURIComponent(id)}`;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(apiUrl(path), {
      ...init,
      headers: { "content-type": "application/json", ...init?.headers },
      cache: "no-store",
    });
  } catch {
    // The API not running is the single most likely failure on a local tool,
    // and "fetch failed" tells the owner nothing about how to fix it.
    throw new ApiError(
      503,
      "api_unreachable",
      `Cannot reach the jobrunner API at ${API}. Start it with \`make api\`.`,
    );
  }

  if (!response.ok) {
    let code = "internal_error";
    let message = response.statusText;
    try {
      const body = (await response.json()) as {
        error?: { code: string; message: string };
      };
      if (body.error) {
        code = body.error.code;
        message = body.error.message;
      }
    } catch {
      /* non-JSON error body; the status line is all there is */
    }
    throw new ApiError(response.status, code, message);
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/**
 * What `/health` reports. `status` is `degraded` when the API answers but
 * cannot reach Postgres — the case a hardcoded "ok" used to hide.
 */
export interface Health {
  status: "ok" | "degraded";
  api: string;
  database: "ok" | "down";
}

export type SetupState = "ok" | "attention" | "blocked" | "unknown";

/** One thing the installation needs, whether it has it, and how to get it. */
export interface SetupItem {
  key: string;
  title: string;
  group: "core" | "credentials" | "discovery" | "tools" | string;
  state: SetupState;
  detail: string;
  /** Commands or edits, in the order to try them. */
  steps: string[];
  /** Non-secret facts behind the verdict. */
  facts: Record<string, string | number | boolean | null>;
  actions: string[];
}

export interface SetupStatus {
  generated_at: string;
  overall: SetupState;
  items: SetupItem[];
}

export interface SystemMetrics {
  load_1m: number | null;
  load_5m: number | null;
  load_15m: number | null;
  ram_used_mib: number | null;
  ram_total_mib: number | null;
  api_uptime_s: number;
  api_peak_rss_mib: number | null;
}

export interface RegistrySyncResult {
  dry_run: boolean;
  summary: string;
  created: number;
  verified: number;
  newer_in_db: number;
  retired: number;
  retired_newer_in_db: number;
  moved_boards: string[];
}

/** Whether the crawler is working, waiting, or stuck waiting for a worker. */
export interface CrawlStatus {
  /** Work held under a current lease, or waiting with a live worker to take it. */
  running: boolean;
  /** Unclaimed work, a dead worker's lapsed claim included; not a sweep scheduled for later. */
  pending: number;
  /** Unclaimed work with no live worker available to drain it. */
  stalled: boolean;
  /** Whether the owner has paused crawler tasks from being claimed. */
  paused?: boolean;
  last_finished_at?: string | null;
  last_status?: string | null;
  /** Newest posting anyone has seen. This is what staleness actually means. */
  newest_posting_at?: string | null;
  /** What is left of each crawl stage, its pace and an estimate. */
  backlog?: StageBacklog[];
}

/** One crawl stage's backlog, from `packages/crawler/progress.py`. */
export interface StageBacklog {
  stage: string;
  kind: string;
  waiting: number;
  scheduled: number;
  running: number;
  /** Distinct companies (or noted companies) still to do. */
  items: number;
  done_recently: number;
  per_minute: number;
  /** Minutes to go at the last half hour's pace; null while not moving. */
  eta_minutes: number | null;
  /** The earlier stage this one is waiting behind. */
  after: string | null;
}

/**
 * Where the registry has got to. `CrawlStatus` answers "is a crawl running";
 * this answers "did my companies get anywhere", which has several quite
 * different causes when the feed is empty.
 */
export interface DiscoveryStatus {
  companies_total: number;
  pending: number;
  unverified: number;
  verified: number;
  retrying: number;
  retrying_next_at?: string | null;
  needs_review: number;
  discovery_queue: number;
  fetch_queue: number;
  postings_total: number;
  postings_open: number;
  postings_unembedded: number;
  matches_total: number;
  corpus_documents: number;
  corpus_min_documents: number;
  weighting: string;
  weighting_reason: string;
}

export interface QueueStart {
  queued: boolean;
  already_waiting: number;
  worker_alive: boolean;
  paused?: boolean;
}

export interface CrawlStop {
  paused: boolean;
  cancelled: number;
  worker_alive: boolean;
}

export interface FabricationGuardState {
  on: boolean;
  /** Set where the API was started, so the switch cannot change it. */
  fixed: boolean;
}

export interface WorkerControls {
  crawler_paused: boolean;
  /** Nothing starts, and nothing being filled is sent. */
  sending_paused: boolean;
  /** Paused because the stored settings could not be read. */
  settings_unreadable: boolean;
  enabled_kinds: string[];
  available_kinds: string[];
  max_workers: number;
  alive_workers: number;
}

export interface RescoreStatus {
  pending: number;
  running: boolean;
  worker_alive: boolean;
  last_status: string | null;
  last_finished_at: string | null;
}

export const api = {
  startCrawl: () => request<QueueStart>("/crawl", { method: "POST" }),
  pauseCrawl: () => request<CrawlStop>("/crawl/pause", { method: "POST" }),
  resumeCrawl: () => request<QueueStart>("/crawl/resume", { method: "POST" }),
  stopCrawl: () => request<CrawlStop>("/crawl/stop", { method: "POST" }),
  workerControls: () => request<WorkerControls>("/crawl/controls"),
  updateWorkerControls: (body: {
    crawler_paused?: boolean;
    sending_paused?: boolean;
    enabled_kinds?: string[];
    kind_updates?: Record<string, boolean>;
    max_workers?: number;
  }) =>
    request<WorkerControls>("/crawl/controls", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  rescoreMatches: () => request<QueueStart>("/matches/rescore", { method: "POST" }),
  rescoreStatus: () => request<RescoreStatus>("/matches/rescore"),
  health: () => request<Health>("/health"),
  crawlStatus: () => request<CrawlStatus>("/crawl/status"),
  hiddenCounts: (itOnly: boolean) => request<HiddenCount[]>(`/hidden?it_only=${itOnly}`),
  hiddenPostings: (kind: HiddenKind, itOnly: boolean, limit: number, offset: number) =>
    request<HiddenPosting[]>(`/hidden/${kind}?${new URLSearchParams({
      it_only: String(itOnly),
      limit: String(limit),
      offset: String(offset),
    })}`),
  companies: (q: string, offset: number, signal?: AbortSignal) =>
    request<CompanyList>(`/companies?${new URLSearchParams({ q, offset: String(offset) })}`, { signal }),
  companyCareers: async (id: string, signal?: AbortSignal) =>
    request<CompanyCareers>(companyPath(id), { signal }),
  submitCareersUrl: async (id: string, careers_url: string) =>
    request<CompanyCareers>(`${companyPath(id)}/careers-url`, {
      method: "PATCH",
      body: JSON.stringify({ careers_url }),
    }),
  discoveryStatus: () => request<DiscoveryStatus>("/companies/status"),
  setupStatus: () => request<SetupStatus>("/setup/status"),
  systemMetrics: () => request<SystemMetrics>("/system/metrics", { signal: AbortSignal.timeout(7000) }),
  registrySync: (dryRun: boolean) =>
    request<RegistrySyncResult>("/setup/registry-sync", {
      method: "POST",
      body: JSON.stringify({ dry_run: dryRun }),
    }),

  applications: () => request<ApplicationListItem[]>("/applications"),
  createApplication: (body: {
    candidate_id: string;
    profile_id: string;
    url: string;
    ats?: string | null;
  }) =>
    request<Application>("/applications", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  application: (id: string) => request<Application>(`/applications/${id}`),
  events: (id: string) =>
    request<ApplicationEvent[]>(`/applications/${id}/events`),
  packet: (id: string) =>
    request<ApplicationPacket>(`/applications/${id}/packet`),
  manualQueue: (limit = 25) =>
    request<ApplicationPacket[]>(`/applications/queue/manual?limit=${limit}`),
  markSubmitted: (id: string, note?: string) =>
    request<Application>(`/applications/${id}/submitted`, {
      method: "POST",
      body: JSON.stringify({ note: note ?? null }),
    }),
  /** The owner checked with the employer: it never arrived. Removes the
   *  ledger row that would otherwise block the job, keeping it as a note. */
  markNotSubmitted: (id: string, note?: string) =>
    request<Application>(`/applications/${id}/not-submitted`, {
      method: "POST",
      body: JSON.stringify({ note: note ?? null }),
    }),
  unsettledSubmissions: () => request<UnsettledSubmission[]>("/submissions/unsettled"),
  candidates: () => request<Candidate[]>("/candidates"),
  // Scoped to a candidate by the API, not optional. Single-user or not,
  // the route requires it.
  resumes: (candidateId: string) =>
    request<Resume[]>(
      `/resumes?candidate_id=${encodeURIComponent(candidateId)}`,
    ),
  resumeParsed: (id: string) => request<ResumeParsed>(`/resumes/${id}/parsed`),

  projects: (candidateId: string) =>
    request<Project[]>(`/projects?candidate_id=${encodeURIComponent(candidateId)}`),
  fabricationGuard: () => request<FabricationGuardState>("/tailoring/guard"),
  switchFabricationGuard: (on: boolean) =>
    request<FabricationGuardState>("/tailoring/guard", {
      method: "PUT",
      body: JSON.stringify({ on }),
    }),
  pdfStyle: () => request<PdfStyleState>("/tailoring/pdf-style"),
  pickPdfStyle: (style: PdfStyle) =>
    request<PdfStyleState>("/tailoring/pdf-style", {
      method: "PUT",
      body: JSON.stringify({ style }),
    }),
  /** Read from GitHub now, and stored nowhere. */
  mergedContributions: (username: string) =>
    request<MergedContributions>(`/projects/contributions?username=${encodeURIComponent(username)}`),
  projectEntries: (resumeId: string) =>
    request<ProjectEntries>(`/projects/entries?resume_id=${encodeURIComponent(resumeId)}`),
  /** Curate a repository (`include`, `pinned`, or linked résumé project). */
  updateProject: (
    projectId: string,
    body: { include?: boolean | null; pinned?: boolean | null; resume_entry?: string | null },
  ) =>
    request<Project>(`/projects/${projectId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  /** Link a repository to the résumé project it backs, or unlink it (null). */
  linkProject: (projectId: string, resumeEntry: string | null) =>
    request<Project>(`/projects/${projectId}`, {
      method: "PATCH",
      body: JSON.stringify({ resume_entry: resumeEntry }),
    }),
  syncProjects: (
    candidateId: string,
    username: string,
    options?: { includePrivate?: boolean; token?: string | null },
  ) =>
    request<ProjectSyncResult>("/projects/sync/github", {
      method: "POST",
      body: JSON.stringify({
        candidate_id: candidateId,
        username,
        include_private: options?.includePrivate ?? false,
        token: options?.token || null,
      }),
    }),

  /** How an ATS reads this profile's résumé against one posting. */
  postingAts: (postingId: string, profileId: string) =>
    request<PostingAts>(
      `/postings/${postingId}/ats?profile_id=${encodeURIComponent(profileId)}`,
    ),

  /**
   * Save an edited résumé. Creates a new version rather than rewriting the one
   * an application may already have sent, re-renders the PDF so the file and
   * the parsed form cannot disagree, and (by default) moves every profile that
   * used the source onto it.
   */
  editResume: (
    id: string,
    body: {
      contact: {
        name?: string;
        email?: string;
        phone?: string;
        location?: string;
        links?: string[];
      };
      sections: Record<string, string[]>;
      adopt?: boolean;
    },
  ) =>
    request<Resume>(`/resumes/${id}/edit`, {
      method: "POST",
      body: JSON.stringify({ adopt: true, ...body }),
    }),
  profiles: () => request<Profile[]>("/profiles"),
  inbox: () => request<InboundMessage[]>("/inbox"),
  /** Filters are the owner's search, passed straight through as query params. */
  matchesFiltered: (query: URLSearchParams) =>
    request<Match[]>(`/matches?${query}`),
  calibration: () => request<Calibration>("/matches/calibration"),
  tracking: (applicationId: string) =>
    request<Tracking>(`/applications/${applicationId}/tracking`),
  linkContact: (
    applicationId: string,
    body: { relationship: string; contact: Partial<Contact> & { name: string } },
  ) =>
    request<LinkedContact>(`/applications/${applicationId}/contacts`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  unlinkContact: (applicationId: string, contactId: string) =>
    request<void>(`/applications/${applicationId}/contacts/${contactId}`, { method: "DELETE" }),
  createTask: (
    applicationId: string,
    body: {
      kind: TaskKind;
      title: string;
      due_at?: string | null;
      reminder_at?: string | null;
      location?: string | null;
    },
  ) =>
    request<ApplicationTask>(`/applications/${applicationId}/tasks`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateTask: (
    taskId: string,
    patch: { checklist?: ChecklistItem[]; completed?: boolean },
  ) =>
    request<ApplicationTask>(`/tasks/${taskId}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteTask: (taskId: string) => request<void>(`/tasks/${taskId}`, { method: "DELETE" }),
  // With the undated ones: a task with no date is due within nothing, and the
  // interview task a recruiter's reply creates has none until it is set.
  upcomingTasks: (days = 14) =>
    request<UpcomingTask[]>(`/tasks?due_within_days=${days}&include_undated=true`),
  decideWithReason: (matchId: string, decision: Decision, reason?: string, note?: string, displayRank?: number) =>
    request<{ id: string; decision: Decision | null; skip_reason: string | null }>(
      `/matches/${matchId}/decision`,
      {
        method: "POST",
        body: JSON.stringify({ decision, reason: reason ?? null, note: note ?? null, display_rank: displayRank }),
      },
    ),
  undoDecision: (matchId: string) =>
    request<{ id: string; decision: Decision | null }>(`/matches/${matchId}/decision`, {
      method: "DELETE",
    }),
  rankingPreferences: () => request<RankingPreference[]>("/ranking/preferences"),
  saveRankingPreference: (body: {
    kind: RankingKind;
    value: string;
    weight: number;
    source?: "explicit" | "suggestion";
    note?: string | null;
  }) =>
    request<RankingPreference>("/ranking/preferences", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteRankingPreference: (id: string) =>
    request<void>(`/ranking/preferences/${id}`, { method: "DELETE" }),
  rankingSuggestions: () => request<RankingSuggestion[]>("/ranking/suggestions"),
  rankingEvaluation: () => request<RankingEvaluation>("/ranking/evaluation"),
  postingHistory: (id: string) => request<PostingHistory>(`/postings/${id}/history`),
  splitPosting: (id: string) =>
    request<PostingHistory>(`/postings/${id}/split`, { method: "POST" }),
  searchPreference: (name: string) =>
    request<SearchPreference>(`/search-preferences/${encodeURIComponent(name)}`),
  saveSearchPreference: (name: string, filters: Record<string, string>) =>
    request<SearchPreference>(`/search-preferences/${encodeURIComponent(name)}`, {
      method: "PUT",
      body: JSON.stringify({ filters }),
    }),
  /**
   * `profileId` is optional because the route is: `/labels/next` picks the
   * only profile when there is one, and refuses to guess when there are
   * several. The screen has to be able to say which.
   */
  labelQueue: (size: number, profileId?: string) =>
    request<LabelCandidate[]>(
      `/labels/next?size=${size}${profileId ? `&profile_id=${profileId}` : ""}`,
    ),
  labelSummary: (profileId?: string) =>
    request<LabelSummary>(
      `/labels/summary${profileId ? `?profile_id=${profileId}` : ""}`,
    ),
  /**
   * `servedStream` is a hint the server may only use to *weaken* the recorded
   * stream, never to strengthen it — it cannot be used to claim `unseen`.
   */
  /**
   * `profileId` matters for the same reason it does on the queue: `POST
   * /labels` refuses to guess when several profiles exist. Scoping only the
   * read left the screen rendering and every grade rejected on submit.
   */
  recordLabel: (
    postingId: string,
    relevance: number,
    servedStream?: string,
    note?: string,
    profileId?: string,
  ) =>
    request<{ id: string; posting_id: string; relevance: number }>("/labels", {
      method: "POST",
      body: JSON.stringify({
        posting_id: postingId,
        relevance,
        note: note ?? null,
        served_stream: servedStream ?? null,
        profile_id: profileId ?? null,
      }),
    }),
  judgmentQueue: (size: number) => request<JudgmentCandidate[]>(`/judgments/next?size=${size}`),
  judgmentSummary: () => request<JudgmentSummary>("/judgments/summary"),
  recordJudgment: (judgmentId: string, relevance: number, note?: string) =>
    request<{ id: string; relevance: number }>(`/judgments/${judgmentId}`, {
      method: "POST",
      body: JSON.stringify({ relevance, note: note ?? null }),
    }),
  digest: () => request<Digest>("/analytics/digest"),
  matchSummary: () => request<MatchSummary>("/matches/summary"),
  /** Returns a confirmation, not a full Match — the handler has no posting. */
  decide: (matchId: string, decision: Decision) =>
    request<{
      id: string;
      decision: Decision | null;
      decided_at: string | null;
    }>(`/matches/${matchId}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),
  unrouted: () => request<InboundMessage[]>("/inbox/unrouted"),

  review: (
    id: string,
    body: {
      approve: boolean;
      answers?: Record<string, unknown>;
      note?: string;
      review_fingerprint?: string | null;
    },
  ) =>
    request<Application>(`/applications/${id}/review`, {
      method: "POST",
      body: JSON.stringify({ answers: {}, ...body }),
    }),

  otp: (id: string, code: string) =>
    request<Application>(`/applications/${id}/otp`, {
      method: "POST",
      body: JSON.stringify({ code }),
    }),

  /**
   * Tailor this posting with the local model and a cloud one, for a choice.
   *
   * `cloud` names the remote half for this comparison only. Omitted, it is
   * whatever real tailoring would use. Naming one moves no setting — the next
   * application routes exactly as it did before.
   */
  compareTailoring: (id: string, clouds?: string[]) =>
    request<Application>(`/applications/${id}/tailoring/compare`, {
      method: "POST",
      // `clouds` rather than `cloud`: each name is another upload of the
      // résumé to another third party, so the list is what the owner ticked
      // and never "everything with a key". Empty sends null, which the server
      // reads as "whatever real tailoring would use".
      body: JSON.stringify({
        clouds: clouds && clouds.length > 0 ? clouds : null,
      }),
    }),

  /**
   * Edit the résumé one application is about to send.
   *
   * Distinct from `editResume` in what it changes, not in how it saves. Both
   * version the document rather than mutating it; this one attaches the result
   * to a single application and leaves the profile's base alone, because on the
   * review screen the subject is one employer.
   */
  editApplicationResume: (
    id: string,
    body: {
      contact: {
        name?: string;
        email?: string;
        phone?: string;
        location?: string;
        links?: string[];
      };
      sections: Record<string, string[]>;
      adopt?: boolean;
    },
  ) =>
    request<Application>(`/applications/${id}/resume/edit`, {
      method: "POST",
      body: JSON.stringify({ adopt: false, ...body }),
    }),

  resumeInsights: (id: string) =>
    request<ResumeInsights>(`/applications/${id}/resume/insights`),

  acknowledgeFinding: (id: string, versionId: string, findingId: string) =>
    request<ResumeFinding>(`/applications/${id}/resume/insights/acknowledgments`, {
      method: "POST",
      body: JSON.stringify({ tailored_version_id: versionId, finding_id: findingId }),
    }),

  /** Send this one. Restricted server-side to the versions that were compared. */
  selectTailoring: (id: string, resumeId: string) =>
    request<Application>(`/applications/${id}/tailoring/select`, {
      method: "POST",
      body: JSON.stringify({ resume_id: resumeId }),
    }),

};

/** Statuses that are waiting on the owner rather than on the machine. */
export const NEEDS_OWNER: ApplicationStatus[] = ["needs_review", "needs_otp"];

export function isTerminal(status: ApplicationStatus): boolean {
  return status === "submitted" || status === "failed";
}
