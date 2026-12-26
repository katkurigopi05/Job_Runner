// Deterministic mock of one application parked at review with a tailored
// résumé: its insights, the acknowledgment route and the approval hold.
// `park({ mismatch })` (wired to `POST /__resume-review`) chooses whether the
// résumé also disagrees with the profile, which cannot be acknowledged.

const applicationId = "00000000-0000-4000-8000-000000000010";
const tailoredId = "00000000-0000-4000-8000-000000000011";
const droppedId = "00000000-0000-4000-8000-000000000012";
const mismatchId = "00000000-0000-4000-8000-000000000013";

const original = "Built data pipelines in Python with 50 endpoints.";
const tailored = "Built Apache Spark data pipelines in Python.";

const finding = (id, kind, message, refs) => ({
  id, kind, severity: "blocking", origin: "rewrite", refs, message, acknowledged_at: null,
});

export function createResumeReviewHandler({ now, candidateId, profileId, resumeId, url, parsed }) {
  let application = null;
  let contradictions = [];
  let isGuardOff = false;

  const error = (json, status, code, message) => {
    json({ error: { code, message } }, status);
    return true;
  };
  const ok = (json, value, status = 200) => {
    json(value, status);
    return true;
  };
  const insights = () => ({
    tailored_version_id: tailoredId, insight_version: 1, guard: isGuardOff ? "off" : "on",
    explanations: [{
      line_id: "experience:1", section: "experience", before: original, after: tailored,
      kinds: ["rephrase", "keyword"], guard: "on",
      terms: [{
        term: "Apache Spark", status: "backed", message: null,
        source: { kind: "shared_section", ref: "skills", excerpt: "Big Data: Apache Spark (PySpark)" },
      }],
    }],
    transferable: [{
      posting_term: "Kafka", backed_skill: "Apache Spark",
      source: { kind: "shared_section", ref: "skills", excerpt: "Big Data: Apache Spark (PySpark)" },
      reason: "Spark processes continuous event streams the way Kafka feeds them.",
    }],
    contradictions,
    seniority: {
      level: "senior", years_required: 5, years_dated: 4, titles: ["Software Engineer"],
      internships: ["Software Engineering Intern"], academic_research: [], gap: "below",
      message: "Dated experience is below the stated minimum.", raised_lines: [],
    },
  });

  return {
    reset() {
      application = null;
      contradictions = [];
    },
    park({ mismatch = false, guardOff = false, reordered = false, ownerEdit = false } = {}) {
      isGuardOff = guardOff;
      contradictions = [
        finding(droppedId, "fact_dropped", "A figure in the source is missing from the rewrite.", ["experience:1"]),
        ...(mismatch
          ? [finding(mismatchId, "profile_mismatch", "The résumé and the profile disagree on employment history.", ["profile:employment_history"])]
          : []),
      ];
      application = {
        id: applicationId, candidate_id: candidateId, profile_id: profileId, url, ats: "greenhouse",
        status: "needs_review", outcome: null, failure_reason: null, created_at: now, updated_at: now,
        tailored_resume_id: tailoredId,
        review: {
          fill_rate: 1,
          resume_diff: {
            changed: reordered ? 0 : 1, unchanged: 3, rejected: 0, answered_by: "synthetic",
            changes: reordered ? [] : [{ original, tailored, unverified: guardOff ? ["names a tool no source has: Kafka"] : [] }],
            ...(ownerEdit ? { owner_pinned: "owner_edit" } : {}),
            project_order: reordered ? ["Fire Forecasts", "Job Search Tool"] : [],
          },
        },
      };
      return application;
    },
    handle(req, requestUrl, body, json) {
      if (application === null) return false;
      const key = `${req.method} ${requestUrl.pathname}`;
      const base = `/applications/${applicationId}`;

      if (key === `GET /resumes/${tailoredId}/parsed`) {
        return ok(json, { id: tailoredId, version: 2, contact: parsed.contact, sections: { skills: 1 }, line_count: 3, parsed, layout: null, base_resume_id: resumeId });
      }
      if (key === `GET ${base}/resume/insights`) return ok(json, insights());
      if (key === `POST ${base}/resume/insights/acknowledgments`) {
        const target = contradictions.find((item) => item.id === body.finding_id);
        if (body.tailored_version_id !== tailoredId || target?.kind === "profile_mismatch") {
          return error(json, 409, "invalid_state", "This finding cannot be acknowledged.");
        }
        if (!target) return error(json, 400, "invalid_request", "Finding not found.");
        contradictions = contradictions.map((item) =>
          item.id === target.id ? { ...item, acknowledged_at: now } : item,
        );
        return ok(json, { ...target, acknowledged_at: now }, 201);
      }
      if (key === `POST ${base}/review`) {
        if (body.approve && contradictions.some((item) => item.acknowledged_at === null)) {
          return error(json, 409, "invalid_state", "Approval held by unresolved résumé findings.");
        }
        return ok(json, { ...application, status: "queued" });
      }
      return false;
    },
  };
}
