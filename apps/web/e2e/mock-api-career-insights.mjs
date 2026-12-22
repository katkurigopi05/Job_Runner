// Deterministic mock of the /insights career analytics API:
//   GET  /analytics/conversion?by=source|company|resume|role
//   GET  /analytics/trends/salary
//   GET  /analytics/trends/skills
//   POST /__career-insights-mode  { conversionError?, salaryError?, skillsError?, empty? }

const conversionFixtures = {
  source: [
    {
      key: "greenhouse",
      submitted: 10,
      replied: 6,
      interviewing: 3,
      offered: 1,
      rejected: 4,
      median_days_to_reply: 4.5,
      small_sample: false,
    },
    {
      key: "lever",
      submitted: 4,
      replied: 3,
      interviewing: 1,
      offered: 0,
      rejected: 1,
      median_days_to_reply: 2,
      small_sample: true,
    },
  ],
  company: [
    {
      key: "Acme Cloud",
      submitted: 5,
      replied: 3,
      interviewing: 2,
      offered: 1,
      rejected: 2,
      median_days_to_reply: 3,
      small_sample: false,
    },
    {
      key: "Beta Labs",
      submitted: 2,
      replied: 1,
      interviewing: 0,
      offered: 0,
      rejected: 1,
      median_days_to_reply: null,
      small_sample: true,
    },
  ],
  resume: [
    {
      key: "Base v1",
      submitted: 8,
      replied: 4,
      interviewing: 2,
      offered: 1,
      rejected: 3,
      median_days_to_reply: 5,
      small_sample: false,
    },
  ],
  role: [
    {
      key: "backend",
      submitted: 9,
      replied: 5,
      interviewing: 3,
      offered: 1,
      rejected: 3,
      median_days_to_reply: 3.5,
      small_sample: false,
    },
  ],
};

const salaryFixtures = [
  { role_family: "backend", month: "2026-01", postings: 4, median_min_yearly: 150000, median_max_yearly: 185000 },
  { role_family: "backend", month: "2026-02", postings: 6, median_min_yearly: 155000, median_max_yearly: 192000 },
  { role_family: "backend", month: "2026-03", postings: 5, median_min_yearly: 160000, median_max_yearly: 200000 },
  // 2-point series: must render points with no trend line.
  { role_family: "ml", month: "2026-01", postings: 3, median_min_yearly: 180000, median_max_yearly: 220000 },
  { role_family: "ml", month: "2026-02", postings: 2, median_min_yearly: 185000, median_max_yearly: 225000 },
];

const skillFixtures = [
  { skill: "Python", week: "2026-01-05", postings: 18, backed_by_base_resume: true },
  { skill: "Python", week: "2026-01-12", postings: 22, backed_by_base_resume: true },
  { skill: "Python", week: "2026-01-19", postings: 25, backed_by_base_resume: true },
  // 2-point series: must render points with no trend line.
  { skill: "Rust", week: "2026-01-05", postings: 7, backed_by_base_resume: false },
  { skill: "Rust", week: "2026-01-12", postings: 9, backed_by_base_resume: false },
];

export function createCareerInsightsHandler() {
  let mode = { conversionError: "", salaryError: "", skillsError: "", empty: false };

  return {
    reset() {
      mode = { conversionError: "", salaryError: "", skillsError: "", empty: false };
    },
    setMode(next) {
      mode = {
        conversionError: next?.conversionError ?? "",
        salaryError: next?.salaryError ?? "",
        skillsError: next?.skillsError ?? "",
        empty: Boolean(next?.empty),
      };
      return { ok: true };
    },
    handle(req, url, _body, json) {
      if (req.method !== "GET") return false;
      if (url.pathname === "/analytics/conversion") {
        if (mode.conversionError) {
          return json({ error: { code: "analytics_unavailable", message: mode.conversionError } }, 503), true;
        }
        const by = url.searchParams.get("by") ?? "source";
        if (!(by in conversionFixtures)) {
          return json({ error: { code: "invalid_group", message: `Unsupported group: ${by}` } }, 400), true;
        }
        return json({ by, rows: mode.empty ? [] : conversionFixtures[by] }), true;
      }
      if (url.pathname === "/analytics/trends/salary") {
        if (mode.salaryError) {
          return json({ error: { code: "analytics_unavailable", message: mode.salaryError } }, 503), true;
        }
        return json(mode.empty ? [] : salaryFixtures), true;
      }
      if (url.pathname === "/analytics/trends/skills") {
        if (mode.skillsError) {
          return json({ error: { code: "analytics_unavailable", message: mode.skillsError } }, 503), true;
        }
        return json(mode.empty ? [] : skillFixtures), true;
      }
      return false;
    },
  };
}
