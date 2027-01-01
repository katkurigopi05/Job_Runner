// Deterministic loopback-only API for browser and Next Server Component requests.
// Unexpected calls fail loudly; this server never forwards to a real service.
import { createServer } from "node:http";
import { createCodingHandler } from "./mock-api-coding.mjs";
import { createCompanionHandler } from "./mock-api-companion.mjs";
import { createCareerInsightsHandler } from "./mock-api-career-insights.mjs";
import { createFollowupsHandler } from "./mock-api-followups.mjs";
import { createCareerHandler } from "./mock-api-career.mjs";
import { createAiReviewHandler } from "./mock-api-ai-review.mjs";
import { createLiveInterviewHandler } from "./mock-api-live.mjs";
import { createInterviewInsightsHandler } from "./mock-api-insights.mjs";
import { createResumeReviewHandler } from "./mock-api-review.mjs";
import { createApprovalHandler } from "./mock-api-approval.mjs";
import { createSystemHandler } from "./mock-api-system.mjs";

const now = "2026-01-15T12:00:00Z";
const candidateId = "00000000-0000-4000-8000-000000000001";
const profileId = "00000000-0000-4000-8000-000000000002";
const resumeId = "00000000-0000-4000-8000-000000000003";
const profile = {
  id: profileId, candidate_id: candidateId, label: "Software Engineering",
  base_resume_id: resumeId, phone: null, location: "Remote, US", work_auth: "Authorized",
  needs_sponsorship: false, citizenship_status: null, salary_expectation: null,
  min_match_score: 0.1, auto_submit: false, target_seniority: null,
  max_required_experience_years: null,
};
const resume = { id: resumeId, candidate_id: candidateId, version: 1, storage_ref: "synthetic", is_default: true, created_at: now };
let resumesList = [resume];
let parsedByResumeId = {};
const match = {
  id: "synthetic-match", profile_id: profileId, posting_id: "synthetic-posting", score: 0.3,
  decision: null, decided_at: null, title: "Software Engineer, Agent Tools",
  location: "Remote, US", url: "https://careers.example.com/jobs/agent-tools", ats_type: "greenhouse",
  first_seen_at: now, published_at: null, last_seen_at: now, lag_hours: null, closed: false,
  board_unanswered: false, board_last_answered_at: null, title_similarity: 0.3, body_similarity: 0.3,
  matched_terms: ["Python"], missing_terms: [], legitimacy: null, rubric: null, excluded_by: [],
  eligibility: { summary: "Unknown — verify with employer", sponsorship: "unstated", citizenship: "unstated", evidence: [] },
  experience: null, compensation: null, requirements: null, sources: [], personalized_score: null,
  adjustments: [], keyword_hits: [],
};
const parsed = { contact: { name: "Alex Rivera", email: "alex@example.com" }, sections: { skills: ["Python"] }, raw_lines: ["Alex Rivera", "Skills", "Python"] };
let matchCompany = null;
let applications = [];
const emptyEvidence = () => ({ candidate_id: candidateId, internships: [], certifications: [] });
let evidence = emptyEvidence();
let rescorePending = false;
let crawlPending = false;
let crawlPaused = false;
let matchDecision = null;
let controlsUnreadable = false;
const defaultWorkerKinds = ["rescore", "apply", "crawl", "crawl_company", "discover_company", "deep_dive_company", "discover", "inbox"];
let workerControls = { crawler_paused: false, enabled_kinds: [...defaultWorkerKinds], available_kinds: [...defaultWorkerKinds], max_workers: 1, alive_workers: 3 };
let calls = [];
let matchFields = {};
let savedMatchFilters = {};
let weekActions = [];
const noContributions = { contributions: [], found: 0, complete: true };
let contributions = noContributions;
let fabricationGuard = { on: true, fixed: false };
const standardPdf = { style: "standard", fixed: false, latex_ready: true };
let pdfStyle = standardPdf;
// A recurring-gap answer (`ChatReply.graph_gaps`): 37 jobs counted, the first
// ten carried in full, the rest read again by id through POST /chat/gap-jobs.
const gapSha = "0123456789abcdef0123456789abcdef01234567";
const gapIds = Array.from({ length: 37 }, (_, n) => `00000000-0000-4000-9000-${String(n).padStart(12, "0")}`);
const gapJob = (id, state = "as_answered") => {
  const n = gapIds.indexOf(id) + 1;
  return {
    posting_id: id, title: `Platform Engineer ${n}`, company: "Example Cloud", location: "Remote, US",
    url: `https://careers.example.com/jobs/platform-${n}`, quote: `Kubernetes is required for platform ${n}`, state,
  };
};
const gapReply = {
  reply: "These skills are directly required across 912 open IT jobs in your area but are not listed on your base résumés:\n\n"
    + "**Kubernetes** — directly required by 37 of 912 open IT jobs in your area. An available project also declares this technology. [P1]\n\n"
    + "Based on all 912 open IT jobs in your area that state a direct requirement. A résumé omission does not mean you lack a skill. Evidence details lists the jobs behind each count.",
  provider: "ollama", model: "qwen3:8b", grounded: true, local: true, shared_mail: false, mail_in_context: false,
  sources: [{ label: "P1", posting_id: gapIds[0], title: "Platform Engineer 1", company: "Example Cloud", location: "Remote, US", url: "https://careers.example.com/jobs/platform-1", cited: true, locations: [] }],
  postings_searched: 912, postings_unsearchable: 0, postings_scope: "open_postings", retrieval_method: "graph",
  retrieval_details: "Graph retrieval read the saved requirements of every open, unskipped posting.\n\nP1: Platform Engineer 1 at Example Cloud: Kubernetes: directly required by 37 of 912 open IT jobs.",
  graph_gaps: [{
    skill: "kubernetes", label: "Kubernetes", source_label: "P1", total: 37, reviewed: 912, posting_ids: gapIds,
    jobs: gapIds.slice(0, 10).map((id) => gapJob(id)),
    projects: [
      { project_id: "00000000-0000-4000-9100-000000000001", repository: "example/infra", url: `https://github.com/example/infra/tree/${gapSha}`, category: "declared", declared_in: ["dependency_file"], commit_sha: gapSha },
      // A file a Resume Studio save verified (`kept_findings.py`).
      {
        project_id: "00000000-0000-4000-9100-000000000002", repository: "example/deploy", url: "https://github.com/example/deploy",
        category: "implemented", declared_in: ["dependency_file"], commit_sha: null,
        implemented_in: [{
          path: "k8s/deployment.yaml", start_line: 3, end_line: 41, commit_sha: gapSha,
          url: `https://github.com/example/deploy/blob/${gapSha}/k8s/deployment.yaml#L3-L41`,
          explanation: "A Kubernetes manifest declares a Deployment with containers.",
        }],
      },
    ],
  }],
};
const liveInterview = createLiveInterviewHandler(now);
const interviewInsights = createInterviewInsightsHandler(liveInterview);
liveInterview.setLiveDeliveryProvider(interviewInsights.getLiveDelivery);

const coding = createCodingHandler(now);
const companion = createCompanionHandler(now);
const system = createSystemHandler(now);
const careerInsights = createCareerInsightsHandler();
const followups = createFollowupsHandler();
const career = createCareerHandler(now);
const aiReview = createAiReviewHandler();
const resumeReview = createResumeReviewHandler({ now, candidateId, profileId, resumeId, url: match.url, parsed });
const approval = createApprovalHandler({ now, candidateId, profileId });
const designPrompts = [
  {
    id: "url-shortener",
    title: "URL Shortener",
    prompt: "Design a globally replicated URL shortener supporting custom aliases, read-heavy redirects, and click analytics.",
    focus: ["hashing", "caching", "read scaling"],
  },
  {
    id: "rate-limiter",
    title: "Distributed Rate Limiter",
    prompt: "Design an API gateway rate limiter enforcing per-tenant burst and sustained quotas across multiple regions.",
    focus: ["token bucket", "redis", "consistency"],
  },
  {
    id: "notification-fanout",
    title: "Notification Fanout",
    prompt: "Design an event-driven notification pipeline delivering email, push, and in-app alerts with deduplication and retries.",
    focus: ["queues", "idempotency", "backpressure"],
  },
];
let designSessions = [];
let studioProjects = [];
let designSessionSeq = 0;

const failures = [];
const emptyHiddenJobs = { counts: [], jobs: [] };
let hiddenJobs = emptyHiddenJobs;

const server = createServer(async (req, res) => {
  const url = new URL(req.url, "http://127.0.0.1");
  const chunks = [];
  for await (const chunk of req) chunks.push(typeof chunk === "string" ? Buffer.from(chunk) : chunk);
  const rawBuf = Buffer.concat(chunks);
  const isBinaryAudio =
    req.headers["content-type"]?.includes("application/octet-stream") ||
    url.pathname.endsWith("/audio");
  const isMultipart = req.headers["content-type"]?.includes("multipart/form-data");
  const body = rawBuf.length
    ? (isBinaryAudio || isMultipart ? { byteLength: rawBuf.length } : JSON.parse(rawBuf.toString("utf8")))
    : null;
  const key = `${req.method} ${url.pathname}`;
  const json = (value, status = 200) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  if (key === "POST /__match-company") {
    matchCompany = body.company;
    return json({ ok: true });
  }
  if (key === "POST /__reset") {
    matchCompany = null;
    applications = []; evidence = emptyEvidence();
    rescorePending = false; crawlPending = false; crawlPaused = false; matchDecision = null; controlsUnreadable = false;
    workerControls = { crawler_paused: false, enabled_kinds: [...defaultWorkerKinds], available_kinds: [...defaultWorkerKinds], max_workers: 1, alive_workers: 3 };
    liveInterview.reset();
    companion.reset();
    interviewInsights.reset();
    resumeReview.reset();
    approval.reset();
    coding.reset();
    careerInsights.reset();
    followups.reset();
    career.reset();
    designSessions = [];
    designSessionSeq = 0;
    studioProjects = [];
    calls = [];
    failures.length = 0;
    hiddenJobs = emptyHiddenJobs;
    matchFields = {}; savedMatchFilters = {}; weekActions = []; contributions = noContributions; fabricationGuard = { on: true, fixed: false }; pdfStyle = standardPdf;
    resumesList = [resume]; parsedByResumeId = {};
    return json({ ok: true });
  }
  if (key === "POST /__match-fields") { matchFields = body; return json({ ok: true }); }
  if (key === "POST /__hidden-jobs") {
    hiddenJobs = body;
    return json({ ok: true });
  }
  if (key === "GET /__calls") return json(calls);
  if (key === "POST /__controls-unreadable") { controlsUnreadable = true; return json({ ok: true }); }
  if (key === "GET /__failures") return json(failures);
  if (key === "POST /__table-fixtures") {
    applications = [
      { id: "synthetic-application", candidate_id: candidateId, profile_id: profileId, url: match.url, ats: "greenhouse", status: "submitted", outcome: "interview", created_at: "2026-01-12T00:00:00Z", updated_at: "2026-01-14T00:00:00Z", failure_reason: null },
      { id: "synthetic-second", candidate_id: candidateId, profile_id: profileId, url: "https://alpha.example/jobs/platform", ats: "lever", status: "submitted", outcome: "rejected", created_at: "2026-01-10T00:00:00Z", updated_at: "2026-01-15T00:00:00Z", failure_reason: null },
    ];
    return json({ ok: true });
  }
  if (key === "POST /__resume-review") {
    applications = [resumeReview.park(body)];
    return json({ ok: true });
  }
  if (key === "POST /__approval") return json(approval.show(body));
  if (key === "POST /__live-review-mode") {
    return json(liveInterview.setReviewMode(body));
  }
  if (key === "POST /__live-insights-mode") {
    return json(interviewInsights.setMode(body));
  }
  if (key === "POST /__week-actions") { weekActions = body; return json({ ok: true }); }
  if (key === "POST /__pdf-style") { pdfStyle = body; return json({ ok: true }); }
  if (key === "POST /__guard") { fabricationGuard = body; return json({ ok: true }); }
  if (key === "POST /__resumes") {
    resumesList = body.resumes ?? [resume];
    parsedByResumeId = body.parsed ?? {};
    return json({ ok: true });
  }
  if (key === "POST /__contributions") { contributions = body; return json({ ok: true }); }
  if (key === "POST /__studio-projects") { studioProjects = body; return json({ ok: true }); }
  if (key === "POST /__coding-mode") return json(coding.setMode(body));
  if (key === "POST /__career-insights-mode") return json(careerInsights.setMode(body));
  if (key === "POST /__followups-mode") return json(followups.setMode(body));
  calls.push({ method: req.method, path: url.pathname, query: url.search, body });
  res.once("finish", () => {
    if (res.statusCode >= 400) failures.push(`${res.statusCode} ${key}${url.search}`);
  });
  if (system.handle(req, url, json)) return;
  if (key === "GET /health") return json({ status: "ok", api: "ok", database: "ok" });
  if (key === "GET /chat/defaults") return json({ provider: "ollama" });
  if (key === "GET /candidates") return json([{ id: candidateId, full_name: "Alex Rivera", email: "alex@example.com" }]);
  if (key === "GET /profiles") return json([profile]);
  if (key === `PATCH /profiles/${profileId}`) return json({ ...profile, ...body });
  if (key === "GET /resumes") return json(resumesList);
  const parsedMatch = req.method === "GET" ? /^\/resumes\/([^/]+)\/parsed$/.exec(url.pathname) : null;
  if (parsedMatch) {
    const id = parsedMatch[1];
    if (id in parsedByResumeId) {
      const custom = parsedByResumeId[id];
      if (!custom) return json({ detail: "Could not parse résumé" }, 422);
      return json(custom);
    }
    if (id === resumeId) {
      return json({ id: resumeId, version: 1, contact: parsed.contact, sections: { skills: 1 }, line_count: 3, parsed, layout: null });
    }
  }
  // Saved as sent, so a test reads what the editor would have stored.
  if (key === `POST /resumes/${resumeId}/edit`) return json({ ...resumesList[0], version: 2 });
  if (key === "GET /projects") return json(studioProjects);
  if (key === "GET /tailoring/pdf-style") return json(pdfStyle);
  if (key === "PUT /tailoring/pdf-style") { pdfStyle = { ...pdfStyle, style: body.style }; return json(pdfStyle); }
  if (key === "GET /tailoring/guard") return json(fabricationGuard);
  if (key === "PUT /tailoring/guard") { fabricationGuard = { ...fabricationGuard, on: body.on }; return json(fabricationGuard); }
  if (key === "GET /projects/contributions") {
    if (contributions.error) return json({ error: contributions.error }, contributions.status);
    return json({ ...contributions, username: url.searchParams.get("username"), read_at: new Date().toISOString() });
  }
  if (key === "GET /projects/entries") return json({ resume_id: resumeId, entries: [], projects: [] });
  if (approval.handle(req, url, body, json)) return;
  if (key === "GET /applications") {
    const matchOf = (application) => application.url === match.url ? { title: match.title, score: match.score } : null;
    return json(applications.map((application) => ({ ...application, match: matchOf(application) })));
  }
  if (key === "GET /applications/queue/manual" || key === "GET /submissions/unsettled") return json([]);
  if (key === "POST /applications") {
    const app = { ...body, id: "synthetic-application", status: "queued", updated_at: now, created_at: now, outcome: null, questions_json: [], review_json: {}, failure_reason: null };
    applications.push(app); return json(app, 201);
  }
  if (key === "GET /matches") {
    if (url.searchParams.get("keywords") === "no-such-role") return json([]);
    const evidence = { work_arrangement: "remote", employment_type: "full_time", source: "greenhouse" };
    const excluded = Object.entries(evidence).some(([key, value]) =>
      url.searchParams.has(key) && url.searchParams.get(key) !== value
    );
    if (url.searchParams.get("leads") === "true") {
      return json([{ ...match, id: "synthetic-lead", title: "Synthetic Lead Engineer", is_lead: true }]);
    }
    const isDecided = url.searchParams.get("undecided_only") === "true" && matchDecision !== null;
    return json(excluded || isDecided ? [] : [{ ...match, company: matchCompany, ...matchFields, decision: matchDecision }]);
  }
  if (url.pathname === `/matches/${match.id}/decision` && ["POST", "DELETE"].includes(req.method)) {
    matchDecision = req.method === "DELETE" ? null : body.decision;
    return json({ id: match.id, decision: matchDecision, decided_at: matchDecision && now, skip_reason: null, decision_note: null });
  }
  if (req.method === "GET" && url.pathname === `/postings/${match.posting_id}/description`) {
    return json({ posting_id: match.posting_id, title: match.title, company: "Example Labs", description: "Requirements: Python and Kubernetes." });
  }
  if (key === "GET /matches/find") {
    return json(url.searchParams.get("q") === "no-such-role" ? [] : [{ posting_id: match.posting_id, title: match.title, company: "Example Labs", location: match.location, has_description: true }]);
  }
  if (key === "GET /matches/summary") return json({ total: 1, undecided: 1, interested: 0, leads: 1 });
  if (key === "GET /matches/calibration") return json({ decided: 0, enough_data: false });
  if (key === "PUT /search-preferences/default") savedMatchFilters = body.filters;
  if (["GET /search-preferences/default", "PUT /search-preferences/default"].includes(key)) {
    return json({ name: "default", filters: savedMatchFilters });
  }
  if (key === "GET /analytics/digest") return json({ window_days: 7, postings_seen: 1, applications_created: 0, applications_submitted: 0, replies_received: 0, awaiting_review: 0, follow_ups_due: 0, quiet_week: true, actions: weekActions });
  if (["GET /inbox", "GET /inbox/unrouted", "GET /tasks"].includes(key)) return json([]);
  if (key === "GET /companies/status") return json({ companies_total: 0 });
  if (key === "GET /hidden") return json(hiddenJobs.counts);
  if (req.method === "GET" && url.pathname.startsWith("/hidden/")) {
    const kind = url.pathname.slice("/hidden/".length);
    const itOnly = url.searchParams.get("it_only") !== "false";
    const offset = Number(url.searchParams.get("offset") ?? 0);
    const limit = Number(url.searchParams.get("limit") ?? 50);
    return json(hiddenJobs.jobs
      .filter((job) => job.reason_kinds.includes(kind) && (!itOnly || job.it))
      .slice(offset, offset + limit));
  }
  if (key === "GET /companies") return json({ items: [], next_offset: null });
  if (["GET /labels/next", "GET /ranking/preferences", "GET /ranking/suggestions"].includes(key)) return json([]);
  if (key === "GET /labels/summary") {
    return json({
      profile_id: profileId, profile: profile.label, total: 0, by_grade: {}, by_stream: {},
      target: 100, remaining: 100, usable: false, notes: [],
    });
  }
  if (key === "GET /ranking/evaluation") {
    return json({
      owner_labels: 0, streams: {}, held_out: 0, preferences: 0, status: "insufficient_labels",
      message: "No labels recorded.", k: 10, learned_model: "", base_ndcg: null, base_interval: null,
      personalized_ndcg: null, personalized_interval: null, promotable: false, blockers: [],
    });
  }
  if (key === "GET /setup/status") return json({ overall: "ok", generated_at: now, items: [] });
  if (key === "GET /interview-coach/context") {
    return json({
      kaggle_35b: { state: "unchecked", ready: false, label: "Qwen4 35B", detail: "" },
      capabilities: {},
      applications: [],
      resumes: [],
    });
  }
  if (key === "GET /interview-coach/attempts") return json([]);
  if (key === "GET /crawl/status") return json({ running: false, pending: crawlPending ? 1 : 0, stalled: crawlPending && !crawlPaused, paused: crawlPaused, last_finished_at: null, last_status: null, newest_posting_at: now, backlog: [] });
  if (key === "POST /crawl") { crawlPending = true; crawlPaused = false; workerControls.crawler_paused = false; return json({ queued: true, already_waiting: 0, worker_alive: false, paused: false }); }
  if (key === "POST /crawl/pause") { crawlPaused = true; workerControls.crawler_paused = true; return json({ paused: true, cancelled: 0, worker_alive: true }); }
  if (key === "POST /crawl/resume") { crawlPaused = false; crawlPending = true; workerControls.crawler_paused = false; return json({ queued: true, already_waiting: 0, worker_alive: true, paused: false }); }
  if (key === "POST /crawl/stop") { const cancelled = crawlPending ? 2 : 0; crawlPending = false; crawlPaused = true; workerControls.crawler_paused = true; return json({ paused: true, cancelled, worker_alive: true }); }
  const sendingPaused = () => controlsUnreadable || !workerControls.enabled_kinds.includes("apply");
  if (key === "GET /crawl/controls") return json({ ...workerControls, sending_paused: sendingPaused(), settings_unreadable: controlsUnreadable });
  if (key === "PUT /crawl/controls") {
    controlsUnreadable = false;
    workerControls = {
      ...workerControls,
      ...(body.crawler_paused !== undefined ? { crawler_paused: body.crawler_paused } : {}),
      ...(body.enabled_kinds !== undefined ? { enabled_kinds: body.enabled_kinds } : {}),
      ...(body.max_workers !== undefined ? { max_workers: body.max_workers } : {}),
    };
    if (body.kind_updates) {
      const enabled = new Set(workerControls.enabled_kinds);
      for (const kind of workerControls.available_kinds) {
        if (body.kind_updates[kind] === true) enabled.add(kind);
        if (body.kind_updates[kind] === false) enabled.delete(kind);
      }
      workerControls = { ...workerControls, enabled_kinds: [...enabled] };
    }
    if (body.sending_paused !== undefined) {
      const others = workerControls.enabled_kinds.filter((kind) => kind !== "apply");
      workerControls = { ...workerControls, enabled_kinds: body.sending_paused ? others : ["apply", ...others] };
    }
    crawlPaused = workerControls.crawler_paused;
    return json({ ...workerControls, sending_paused: sendingPaused(), settings_unreadable: false });
  }
  if (key === "POST /matches/rescore") { rescorePending = true; return json({ queued: true, already_waiting: 0, worker_alive: true }, 202); }
  if (key === "GET /matches/rescore") {
    const pending = rescorePending;
    rescorePending = false;
    return json({ pending: pending ? 1 : 0, running: pending, worker_alive: true, last_status: "done", last_finished_at: now });
  }
  if (key === "GET /events/applications") {
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.end(': deterministic offline stream\n\n'); return;
  }
  if (key === `GET /profiles/${profileId}/evidence`) return json(evidence);
  if (key === `PUT /profiles/${profileId}/evidence`) {
    const withIds = (list, prefix) => list.map((item, index) => ({ ...item, id: `${prefix}-${index}` }));
    evidence = {
      candidate_id: candidateId,
      internships: withIds(body.internships, "internship"),
      certifications: withIds(body.certifications, "certification"),
    };
    return json(evidence);
  }
  if (key === "POST /resumes/synthesize") {
    const added = evidence.internships.filter((item) => item.verified);
    const experience = added.flatMap((item) => [`${item.role}, ${item.company}  ${item.started}`, ...item.bullets]);
    const ats = { parse: 1, keywords: 0.5, overall: 0.8, supported: ["Python"], missing: ["Kubernetes"], findings: [], skills_supported: ["Python"], skills_missing: ["Kubernetes"] };
    return json({
      role_track: body.role_track, role_label: "Software Engineer", base_resume_id: resumeId, base_version: 1,
      contact: { ...parsed.contact, phone: null, links: [] },
      sections: { experience, skills: ["Python"] },
      lines: {
        experience: experience.map((text) => ({ text, origin: "internship", label: "Example Labs", original: null })),
        skills: [{ text: "Python", origin: "resume", label: "", original: null }],
      },
      html: "<h1>Alex Rivera</h1><p>Python</p>",
      bullets: [], terms: [{ term: "Python", status: "covered", sources: ["shared"] }, { term: "Kubernetes", status: "gap", sources: [] }],
      projects: [], ats_before: { ...ats, keywords: 0.5 }, ats_after: ats,
      added: added.map((item) => `${item.role}, ${item.company}`), skipped: [], tailored_by: null, calls: 0,
    });
  }
  if (key === "POST /resumes/synthesize/save") {
    return json({ resume: { ...resume, id: "00000000-0000-4000-8000-000000000004", version: 2, is_default: false }, adopted: body.adopt, layout: body.layout ?? "standard" }, 201);
  }
  if (key === "POST /chat/stream") {
    res.writeHead(200, { "Content-Type": "application/x-ndjson" });
    res.end(JSON.stringify({ type: "done", reply: gapReply }) + "\n"); return;
  }
  if (key === "POST /chat/gap-jobs") {
    return json({ skill: body.skill, jobs: body.posting_ids.map((id) => gapJob(id, id === gapIds[12] ? "closed" : "current")) });
  }
  if (aiReview.handle(req, url, body, json)) return;
  if (coding.handle(req, url, body, json)) return;
  if (careerInsights.handle(req, url, body, json)) return;
  if (followups.handle(req, url, body, json)) return;
  if (career.handle(req, url, body, json)) return;
  if (key === "GET /interview/any-job/voices") {
    return json({ is_ready: false, detail: "The voices are not installed.", default: "af_heart", voices: [] });
  }
  if (key === "GET /interview/any-job/example") return json(null);
  if (key === "GET /interview/any-job/exams") return json({ exams: [], readiness: null, broken: [] });
  if (key === "GET /interview/any-job/memory") return json({ jobs: [], practices: [], broken: [] });
  if (key === "GET /interview/any-job/sessions/1/export") {
    res.writeHead(200, {
      "Content-Type": "application/json",
      "Content-Disposition": 'attachment; filename="practice-2026-12-28.json"',
    });
    res.end(JSON.stringify({ format: "jobrunner.practice", version: 1 }));
    return;
  }
  if (key === "GET /interview/design/prompts") {
    return json(designPrompts);
  }
  if (key === "GET /interview/design/sessions") {
    return json(designSessions);
  }
  if (key === "POST /interview/design/sessions") {
    const id = `00000000-0000-4000-8500-${String(++designSessionSeq).padStart(12, "0")}`;
    const created = {
      id,
      prompt_id: body?.prompt_id ?? null,
      scene: body?.scene && typeof body.scene === "object" ? body.scene : {},
      notes: typeof body?.notes === "string" ? body.notes : "",
      created_at: now,
      updated_at: now,
    };
    designSessions = [created, ...designSessions];
    return json(created, 201);
  }
  const designSessionMatch = url.pathname.match(/^\/interview\/design\/sessions\/([^/]+)$/);
  if (designSessionMatch) {
    const sessionId = decodeURIComponent(designSessionMatch[1]);
    const index = designSessions.findIndex((item) => item.id === sessionId);
    if (index === -1) {
      return json({ error: { code: "not_found", message: `Unknown design session ${sessionId}` } }, 404);
    }
    if (req.method === "GET") {
      return json(designSessions[index]);
    }
    if (req.method === "PATCH") {
      const current = designSessions[index];
      const updated = {
        ...current,
        ...(body?.scene !== undefined ? { scene: body.scene } : {}),
        ...(body?.notes !== undefined ? { notes: body.notes } : {}),
        updated_at: "2026-01-15T12:01:00Z",
      };
      designSessions = [updated, ...designSessions.filter((item) => item.id !== sessionId)];
      return json(updated);
    }
  }
  if (resumeReview.handle(req, url, body, json)) return;
  if (interviewInsights.handle(req, url, body, json)) return;
  if (await companion.handle(req, url, body, json)) return;
  if (await liveInterview.handle(req, res, url, rawBuf, body, json)) return;
  console.error(`Unexpected mock API request: ${key}`);
  json({ error: { code: "not_found", message: `No synthetic fixture for ${key}` } }, 404);
});
server.listen(Number(process.env.E2E_API_PORT ?? 18321), "127.0.0.1");
