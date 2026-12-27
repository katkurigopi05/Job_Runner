/**
 * What `GET /applications/{id}/resume/insights` returns, and the two questions
 * the review screen asks of it: which explanation belongs to a diff line, and
 * what is holding approval. Computed by the API; nothing here writes a résumé.
 */

export interface InsightSource {
  kind: "resume_entry" | "shared_section" | "project_metadata" | "repo_evidence";
  ref: string;
  excerpt: string;
}

export interface ExplainedTerm {
  term: string;
  status: "backed" | "unverified";
  source: InsightSource | null;
  message: string | null;
}

export interface ChangeExplanation {
  line_id: string;
  section: string;
  before: string;
  after: string;
  kinds: ("rephrase" | "reorder" | "emphasis" | "keyword")[];
  terms: ExplainedTerm[];
  guard: "on" | "off";
}

export interface TransferableSkill {
  posting_term: string;
  backed_skill: string;
  source: InsightSource;
  reason: string;
}

export interface ResumeFinding {
  id: string;
  kind:
    | "fact_changed"
    | "fact_dropped"
    | "date_order"
    | "date_overlap"
    | "tenure_claim"
    | "summary_unbacked"
    | "profile_mismatch";
  severity: "blocking" | "warning" | "info";
  origin: "rewrite" | "owner_edit";
  refs: string[];
  message: string;
  acknowledged_at: string | null;
}

export interface ResumeSeniority {
  level: "intern" | "junior" | "mid" | "senior" | "staff" | "principal" | "unknown";
  years_required: number | null;
  years_dated: number | null;
  titles: string[];
  internships: string[];
  academic_research: string[];
  gap: "meets" | "below" | "above" | "unknown";
  message: string;
  raised_lines: string[];
}

export interface ResumeInsights {
  tailored_version_id: string;
  insight_version: number;
  guard: "on" | "off";
  explanations: ChangeExplanation[];
  transferable: TransferableSkill[];
  contradictions: ResumeFinding[];
  seniority: ResumeSeniority;
}

const SOURCE_LABELS: Record<InsightSource["kind"], string> = {
  resume_entry: "Résumé entry",
  shared_section: "Résumé section",
  project_metadata: "GitHub project",
  repo_evidence: "Repository file",
};

export function sourceLabel(source: InsightSource): string {
  return `${SOURCE_LABELS[source.kind]}: ${source.ref}`;
}

/** Still stops approval: blocking, and not acknowledged on this version. */
export function isHolding(finding: ResumeFinding): boolean {
  return finding.severity === "blocking" && finding.acknowledged_at === null;
}

/** A §2.2 profile mismatch is fixed, never acknowledged away. */
export function canAcknowledge(finding: ResumeFinding): boolean {
  return isHolding(finding) && finding.kind !== "profile_mismatch";
}

/** Why Approve is disabled, or null when no finding holds it. */
export function approvalHold(insights: ResumeInsights | null): string | null {
  const holding = insights?.contradictions.filter(isHolding) ?? [];
  if (holding.length === 0) return null;

  const toAcknowledge = holding.filter(canAcknowledge).length;
  const toFix = holding.length - toAcknowledge;
  const reasons = [
    toFix > 0
      ? `${toFix} profile mismatch${toFix === 1 ? "" : "es"} must be fixed`
      : null,
    toAcknowledge > 0
      ? `${toAcknowledge} blocking finding${toAcknowledge === 1 ? "" : "s"} must be fixed or acknowledged`
      : null,
  ].filter(Boolean);
  return `Approval is held: ${reasons.join(", and ")}. See “Résumé checks” above.`;
}

/**
 * The explanation for one line of the diff, matched on its text. The API lists
 * them in the diff's order, but a line shown beside the wrong explanation is
 * worse than one shown without any.
 */
export function explanationFor(
  insights: ResumeInsights | null,
  change: { original: string; tailored: string },
): ChangeExplanation | null {
  return (
    insights?.explanations.find(
      (line) => line.before === change.original && line.after === change.tailored,
    ) ?? null
  );
}

const unbacked = (explanation: ChangeExplanation) =>
  explanation.terms
    .filter((term) => term.status === "unverified")
    .map((term) => term.message ?? term.term);

/** What one line of the diff says that the résumé does not back. */
export function unverifiedIn(
  insights: ResumeInsights | null,
  change: { original: string; tailored: string; unverified?: string[] },
): string[] {
  if (change.unverified?.length) return change.unverified;
  const explanation = explanationFor(insights, change);
  return explanation ? unbacked(explanation) : [];
}

/**
 * Every line that differs from the original résumé, for one whose run recorded
 * no diff of its own: a reused résumé, or one the owner edited or chose.
 * `before` is empty on an added line and `line` on a removed one.
 */
export function comparedLines(
  insights: ResumeInsights | null,
): { before: string; line: string; reasons: string[] }[] {
  return (insights?.explanations ?? []).map((explanation) => ({
    before: explanation.before,
    line: explanation.after,
    reasons: unbacked(explanation),
  }));
}
