// Keep these values in sync with MatchFeedFilterQuery in packages/core/schemas_search.py.
export const EVIDENCE_OPTIONS = {
  work_arrangement: { remote: "Remote", hybrid: "Hybrid", onsite: "On-site" },
  employment_type: {
    full_time: "Full-time", part_time: "Part-time", contract: "Contract", internship: "Internship",
  },
  source: {
    ashby: "Ashby", breezy: "Breezy", greenhouse: "Greenhouse", icims: "iCIMS",
    dice: "Dice", jazzhr: "JazzHR", jobvite: "Jobvite", jsonld: "JSON-LD",
    lever: "Lever", oracle: "Oracle", paylocity: "Paylocity",
    phenom: "Phenom", rippling: "Rippling",
    teamtailor: "Teamtailor", workable: "Workable", workday: "Workday",
  },
} as const;

export const EVIDENCE_LABELS = {
  work_arrangement: "Work arrangement",
  employment_type: "Employment type",
  source: "Source",
} satisfies Record<keyof typeof EVIDENCE_OPTIONS, string>;

const FILTER_KEYS = [
  "leads",
  "keywords",
  "role",
  "locations",
  "remote",
  ...Object.keys(EVIDENCE_OPTIONS),
  "min_seniority",
  "max_seniority",
  "posted_within_days",
  "min_salary",
  "salary_currency",
  "salary_period",
  "include_unknown_salary",
  "salary_unstated_period_as_year",
  "wanted_skills",
  "lacking_skills",
  "include_unknown_skills",
  "max_education",
  "include_unknown_education",
  "sponsorship",
  "include_unknown_sponsorship",
  "exclude_citizenship_restricted",
  "rank",
] as const;

export function matchFeedQuery(params: Record<string, string | string[] | undefined>) {
  const query = new URLSearchParams({ include_applied: "false" });
  for (const key of FILTER_KEYS) {
    const value = params[key];
    if (typeof value === "string" && value) query.set(key, value);
  }
  return query;
}

export function updateMatchFilter(params: { toString(): string }, key: string, value: string) {
  const next = new URLSearchParams(params.toString());
  if (value) next.set(key, value);
  else next.delete(key);
  return next;
}
