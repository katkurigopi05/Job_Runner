// Deterministic loopback-only API for browser and Next Server Component requests.
// Unexpected calls fail loudly; this server never forwards to a real service.
import { createServer } from "node:http";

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
const match = {
  id: "synthetic-match", profile_id: profileId, posting_id: "synthetic-posting", score: 0.3,
  decision: null, decided_at: null, title: "Software Engineer, Agent Tools",
  location: "Remote, US", url: "https://careers.example.com/jobs/agent-tools", ats_type: "greenhouse",
  first_seen_at: now, published_at: null, lag_hours: null, closed: false,
  board_unanswered: false, board_last_answered_at: null, title_similarity: 0.3, body_similarity: 0.3,
  matched_terms: ["Python"], missing_terms: [], legitimacy: null, rubric: null, excluded_by: [],
  eligibility: { summary: "Unknown — verify with employer", sponsorship: "unstated", citizenship: "unstated", evidence: [] },
  experience: null, compensation: null, requirements: null, sources: [], personalized_score: null,
  adjustments: [], keyword_hits: [],
};
const parsed = { contact: { name: "Alex Rivera", email: "alex@example.com" }, sections: { skills: ["Python"] }, raw_lines: ["Alex Rivera", "Skills", "Python"] };
let applications = [];
const emptyEvidence = () => ({ candidate_id: candidateId, internships: [], certifications: [] });
let evidence = emptyEvidence();
let rescorePending = false;
let crawlPending = false;
let crawlPaused = false;
const defaultWorkerKinds = ["rescore", "apply", "crawl", "crawl_company", "discover_company", "deep_dive_company", "discover", "inbox"];
let workerControls = { crawler_paused: false, enabled_kinds: [...defaultWorkerKinds], available_kinds: [...defaultWorkerKinds], max_workers: 1, alive_workers: 1 };
let calls = [];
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
const liveReadiness = {
  whisper_model: "base.en",
  whisper_loaded: true,
  ffmpeg: true,
  kaggle_state: "ready",
  remote_available: true,
  disclosure: {
    provider: "kaggle",
    sends: [
      "Current interview question and your answer transcript text",
      "Target interview type and difficulty level",
    ],
    never_sends: [
      "Raw microphone audio or camera video",
      "Saved salary expectations, work authorization, or recruiter emails",
    ],
  },
  review_disclosure: {
    provider: "kaggle",
    sends: [
      "each answer's transcript, as text",
      "the question it answered, when it is a question from the question bank",
    ],
    never_sends: [
      "audio or video",
      "answers about work authorization, sponsorship, salary or employment history",
      "questions built from your plans, résumé or project names",
      "résumé text, recruiter mail, profile answers or contact details",
    ],
  },
};
const LIVE_QUESTIONS = [
  {
    question_key: "beh-incident-1",
    topic: "debugging",
    text: "Tell me about a production bug you diagnosed and how you verified the fix.",
  },
  {
    question_key: "beh-tradeoff-2",
    topic: "architecture",
    text: "Walk me through a technical trade-off you made under a tight deadline.",
  },
  {
    question_key: "beh-collab-3",
    topic: "collaboration",
    text: "Describe a time you disagreed with a teammate on design and how you resolved it.",
  },
];
let liveSessionCounter = 0;
let liveSessions = new Map();
let liveAudioBuffers = new Map();
let liveClosedAnswers = new Set();
let liveReports = new Map();
let liveReviewMode = { unreachable: false, delayMs: 0 };

function resetLiveInterview() {
  liveSessionCounter = 0;
  liveSessions = new Map();
  liveAudioBuffers = new Map();
  liveClosedAnswers = new Set();
  liveReports = new Map();
  liveReviewMode = { unreachable: false, delayMs: 0 };
}

function liveError(json, code, message, status) {
  return json({ error: { code, message } }, status);
}

function liveBuildMetrics(text, audioS) {
  const words = text.trim() ? text.trim().split(/\s+/).length : 0;
  const duration = audioS > 0 ? Number(audioS.toFixed(2)) : 0;
  const wpm = duration > 0 && words > 0 ? Number(((words / duration) * 60).toFixed(1)) : null;
  return {
    duration_s: duration,
    words,
    words_per_minute: wpm,
    filler_count: 0,
    fillers: {},
    long_pauses: 0,
    longest_pause_s: null,
    repeated_phrases: [],
    volume: duration > 0 ? "ok" : null,
    clipping_ratio: duration > 0 ? 0.0 : null,
  };
}

function liveBuildReport(session) {
  const questions = [];
  const answersByQuestion = new Map();
  for (const turn of session.turns) {
    if ("answer_id" in turn) {
      answersByQuestion.set(turn.question_seq, turn);
    }
  }
  let totalWords = 0;
  let totalDuration = 0;
  let hasAnswers = false;
  for (const turn of session.turns) {
    if (!("kind" in turn)) continue;
    const ans = answersByQuestion.get(turn.seq) ?? null;
    if (ans) {
      hasAnswers = true;
      totalWords += ans.metrics.words;
      totalDuration += ans.metrics.duration_s;
    }
    questions.push({
      question_seq: turn.seq,
      question: turn.text,
      answer: ans ? ans.text : null,
      metrics: ans ? ans.metrics : null,
      notes: ans ? ans.notes : [],
    });
  }
  const totals = hasAnswers
    ? {
        duration_s: Number(totalDuration.toFixed(2)),
        words: totalWords,
        words_per_minute:
          totalDuration > 0 ? Number(((totalWords / totalDuration) * 60).toFixed(1)) : null,
        filler_count: 0,
        fillers: {},
        long_pauses: 0,
        longest_pause_s: null,
        repeated_phrases: [],
        volume: totalDuration > 0 ? "ok" : null,
        clipping_ratio: totalDuration > 0 ? 0.0 : null,
      }
    : null;
  const nextSteps = [
    {
      source: "measured",
      category: "pace",
      status: "pass",
      detail: "Speaking pace and audio levels stayed clear across recorded answers.",
    },
    {
      source: "rules",
      category: "structure",
      status: "warn",
      detail: "State the concrete measurable outcome early in each behavioral answer.",
    },
  ];
  if (session.config.remote_ai) {
    nextSteps.push({
      source: "model",
      category: "depth",
      status: "pass",
      detail: "Remote AI (Kaggle) noted clear root-cause verification steps.",
    });
  }
  return {
    session_id: session.id,
    questions,
    totals,
    next_steps: nextSteps,
    used_remote_ai: Boolean(session.config.remote_ai),
  };
}

async function handleInterviewLive(req, res, url, rawBuf, body, json) {
  const pathname = url.pathname;
  if (!pathname.startsWith("/interview/live")) return false;

  if (req.method === "GET" && pathname === "/interview/live/readiness") {
    json(liveReadiness);
    return true;
  }

  if (req.method === "POST" && pathname === "/interview/live/sessions") {
    liveSessionCounter += 1;
    const id = `00000000-0000-4000-8500-${String(liveSessionCounter).padStart(12, "0")}`;
    const durationMinutes = Number(body?.duration_minutes ?? 30);
    const difficulty = body?.difficulty ?? "adaptive";
    const config = {
      interview_type: body?.interview_type ?? "behavioral",
      difficulty,
      duration_minutes: durationMinutes,
      interviewer: body?.interviewer ?? "neutral",
      mode: body?.mode ?? "mock",
      feedback: body?.feedback ?? "minimal",
      application_id: body?.application_id ?? null,
      plan_id: body?.plan_id ?? null,
      resume_id: body?.resume_id ?? null,
      remote_ai: Boolean(body?.remote_ai ?? false),
    };
    const createdAt = new Date(Date.parse(now) + liveSessionCounter * 1000).toISOString();
    const session = {
      id,
      config,
      state: "created",
      elapsed_s: 0,
      remaining_s: durationMinutes * 60,
      current_difficulty: difficulty === "adaptive" ? "medium" : difficulty,
      turns: [],
      checkpoint: { phase: "IDLE", open_answer_id: null },
      created_at: createdAt,
      started_at: null,
      finished_at: null,
    };
    liveSessions.set(id, session);
    json(session, 201);
    return true;
  }

  if (req.method === "GET" && pathname === "/interview/live/sessions") {
    const limit = Math.min(100, Math.max(1, Number(url.searchParams.get("limit") ?? 20)));
    const all = Array.from(liveSessions.values()).reverse();
    const items = all.slice(0, limit).map((session) => ({
      id: session.id,
      interview_type: session.config.interview_type,
      state: session.state,
      questions: session.turns.filter((t) => "kind" in t).length,
      answers: session.turns.filter((t) => "answer_id" in t).length,
      duration_minutes: session.config.duration_minutes,
      elapsed_s: session.elapsed_s,
      created_at: session.created_at,
      finished_at: session.finished_at,
    }));
    json({ items, next_cursor: null });
    return true;
  }

  const audioMatch = pathname.match(
    /^\/interview\/live\/sessions\/([^/]+)\/answers\/([^/]+)\/audio$/,
  );
  if (audioMatch) {
    const [, sessionId, answerId] = audioMatch;
    const session = liveSessions.get(sessionId);
    if (!session) {
      liveError(json, "not_found", "No such interview session.", 404);
      return true;
    }
    if (session.state !== "active") {
      liveError(json, "invalid_state", "The interview session is not active.", 409);
      return true;
    }
    const bufKey = `${sessionId}:${answerId}`;
    if (req.method === "DELETE") {
      liveAudioBuffers.delete(bufKey);
      liveClosedAnswers.add(bufKey);
      res.writeHead(204);
      res.end();
      return true;
    }
    if (req.method === "PUT") {
      if (liveClosedAnswers.has(bufKey)) {
        liveError(json, "invalid_state", "Audio answer is already finalized or discarded.", 409);
        return true;
      }
      const seq = Number(url.searchParams.get("seq") ?? 0);
      const entry = liveAudioBuffers.get(bufKey) ?? { seqs: new Set(), totalBytes: 0, maxSeq: 0 };
      if (!entry.seqs.has(seq)) {
        entry.seqs.add(seq);
        entry.totalBytes += rawBuf.length;
        entry.maxSeq = Math.max(entry.maxSeq, seq);
        liveAudioBuffers.set(bufKey, entry);
      }
      const audioS = Number((entry.totalBytes / 32000).toFixed(2));
      const stableText =
        entry.seqs.size > 1 ? "I led the database migration" : "";
      const text =
        entry.seqs.size > 1
          ? "I led the database migration and reduced query latency by forty percent."
          : "I led the database migration";
      json({
        answer_id: answerId,
        seq: entry.maxSeq,
        text,
        stable_text: stableText,
        audio_s: audioS,
      });
      return true;
    }
  }

  const finalizeMatch = pathname.match(
    /^\/interview\/live\/sessions\/([^/]+)\/answers\/([^/]+)\/finalize$/,
  );
  if (req.method === "POST" && finalizeMatch) {
    const [, sessionId, answerId] = finalizeMatch;
    const session = liveSessions.get(sessionId);
    if (!session) {
      liveError(json, "not_found", "No such interview session.", 404);
      return true;
    }
    if (session.state !== "active") {
      liveError(json, "invalid_state", "The interview session is not active.", 409);
      return true;
    }
    const existing = session.turns.find((t) => "answer_id" in t && t.answer_id === answerId);
    if (existing) {
      json(existing);
      return true;
    }
    const bufKey = `${sessionId}:${answerId}`;
    const entry = liveAudioBuffers.get(bufKey);
    const audioS = entry ? entry.totalBytes / 32000 : 0;
    liveAudioBuffers.delete(bufKey);
    liveClosedAnswers.add(bufKey);
    const text =
      (typeof body?.text === "string" && body.text.trim()) ||
      "I led the database migration and reduced query latency by forty percent.";
    const metrics = liveBuildMetrics(text, audioS);
    const notes = [
      {
        source: "measured",
        category: "delivery",
        status: "pass",
        detail: `${metrics.words} words recorded.`,
      },
      {
        source: "rules",
        category: "relevance",
        status: "pass",
        detail: "Answer addressed the question directly.",
      },
    ];
    const turn = {
      seq: session.turns.length,
      answer_id: answerId,
      question_seq: Number(body?.question_seq ?? 0),
      text,
      corrected: false,
      words: [],
      metrics,
      notes,
      created_at: now,
    };
    session.turns.push(turn);
    session.elapsed_s = Number((session.elapsed_s + Math.max(5, audioS)).toFixed(1));
    session.remaining_s = Math.max(0, Number((session.config.duration_minutes * 60 - session.elapsed_s).toFixed(1)));
    json(turn);
    return true;
  }

  const correctionMatch = pathname.match(
    /^\/interview\/live\/sessions\/([^/]+)\/turns\/(\d+)$/,
  );
  if (req.method === "PATCH" && correctionMatch) {
    const [, sessionId, seqStr] = correctionMatch;
    const session = liveSessions.get(sessionId);
    if (!session) {
      liveError(json, "not_found", "No such interview session.", 404);
      return true;
    }
    const seq = Number(seqStr);
    const turn = session.turns.find((t) => "answer_id" in t && t.seq === seq);
    if (!turn) {
      liveError(json, "not_found", "No such candidate turn.", 404);
      return true;
    }
    turn.text = String(body?.text ?? turn.text);
    turn.corrected = true;
    json(turn);
    return true;
  }

  const subMatch = pathname.match(/^\/interview\/live\/sessions\/([^/]+)\/([^/]+)$/);
  if (subMatch) {
    const [, sessionId, sub] = subMatch;
    const session = liveSessions.get(sessionId);
    if (!session) {
      liveError(json, "not_found", "No such interview session.", 404);
      return true;
    }

    if (req.method === "PUT" && sub === "checkpoint") {
      session.checkpoint = {
        phase: body?.phase ?? session.checkpoint.phase,
        open_answer_id: body?.open_answer_id ?? null,
      };
      json(session);
      return true;
    }

    if (req.method === "GET" && sub === "report") {
      if (session.state !== "completed") {
        liveError(json, "invalid_state", "Report is available only after the session finishes.", 409);
        return true;
      }
      const report = liveReports.get(sessionId) ?? liveBuildReport(session);
      liveReports.set(sessionId, report);
      json(report);
      return true;
    }

    if (req.method === "POST" && sub === "review") {
      if (session.state !== "completed") {
        liveError(json, "invalid_state", "Session review is available only after the session finishes.", 409);
        return true;
      }
      if (body?.consent !== true) {
        liveError(json, "invalid_request", "Explicit consent: true is required to review with Kaggle.", 400);
        return true;
      }
      if (liveReviewMode.delayMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, liveReviewMode.delayMs));
      }
      if (liveReviewMode.unreachable) {
        liveError(json, "internal_error", "Kaggle notebook is unreachable; nothing was saved.", 500);
        return true;
      }
      const report = liveReports.get(sessionId) ?? liveBuildReport(session);
      const alreadyReviewed = report.questions.some((q) =>
        q.notes.some((note) => note.source === "model"),
      );
      if (!alreadyReviewed) {
        for (const item of report.questions) {
          if (!item.answer) continue;
          item.notes = [
            ...item.notes,
            {
              source: "model",
              category: "relevance",
              status: "pass",
              detail: "Directly addressed the core question asked.",
            },
            {
              source: "model",
              category: "depth",
              status: "warn",
              detail: "Explain how you confirmed the fix held under production load.",
            },
            {
              source: "model",
              category: "outline",
              status: "warn",
              detail: "Open with the impact, explain how you isolated the cause, and end with the verified metric.",
            },
          ];
        }
        report.used_remote_ai = true;
        liveReports.set(sessionId, report);
      }
      json(report);
      return true;
    }

    if (req.method === "POST" && sub === "next") {
      if (session.state !== "active") {
        liveError(json, "invalid_state", "The interview session is not active.", 409);
        return true;
      }
      const answered = new Set(
        session.turns.filter((t) => "answer_id" in t).map((t) => t.question_seq),
      );
      const last = session.turns[session.turns.length - 1];
      if (last && "kind" in last && !answered.has(last.seq)) {
        json(last);
        return true;
      }
      const askedCount = session.turns.filter((t) => "kind" in t).length;
      const isClosing = session.remaining_s < 90;
      const usePostingQuestion =
        !isClosing && askedCount === 0 && Boolean(session.config.application_id) && Boolean(session.config.remote_ai);
      const template = LIVE_QUESTIONS[askedCount % LIVE_QUESTIONS.length];
      const nextTurn = {
        seq: session.turns.length,
        kind: isClosing ? "closing" : "question",
        question_key: isClosing
          ? "closing-wrap"
          : usePostingQuestion
            ? "posting-1"
            : `${template.question_key}-${askedCount}`,
        text: isClosing
          ? "We are nearly out of time. What questions do you have for the team?"
          : usePostingQuestion
            ? "The posting highlights reliable distributed pipelines. Tell me about one you built and operated."
            : template.text,
        topic: isClosing ? "closing" : usePostingQuestion ? "posting" : template.topic,
        difficulty: session.current_difficulty,
        source: isClosing ? "bank" : usePostingQuestion ? "posting" : "bank",
        created_at: now,
      };
      session.turns.push(nextTurn);
      json(nextTurn);
      return true;
    }

    if (req.method === "POST" && ["start", "pause", "resume", "finish"].includes(sub)) {
      if (sub === "start") {
        if (session.state === "created") {
          session.state = "active";
          session.started_at = now;
        } else if (session.state !== "active") {
          liveError(json, "invalid_state", `Cannot start a ${session.state} session.`, 409);
          return true;
        }
      } else if (sub === "pause") {
        if (session.state === "active") {
          session.state = "paused";
        } else if (session.state !== "paused") {
          liveError(json, "invalid_state", `Cannot pause a ${session.state} session.`, 409);
          return true;
        }
      } else if (sub === "resume") {
        if (session.state === "paused") {
          session.state = "active";
        } else if (session.state !== "active") {
          liveError(json, "invalid_state", `Cannot resume a ${session.state} session.`, 409);
          return true;
        }
      } else if (sub === "finish") {
        if (session.state === "active" || session.state === "paused") {
          session.state = "completed";
          session.finished_at = now;
          session.checkpoint = { phase: "COMPLETED", open_answer_id: null };
          liveReports.set(sessionId, liveBuildReport(session));
        } else if (session.state !== "completed") {
          liveError(json, "invalid_state", `Cannot finish a ${session.state} session.`, 409);
          return true;
        }
      }
      json(session);
      return true;
    }
  }

  const singleMatch = pathname.match(/^\/interview\/live\/sessions\/([^/]+)$/);
  if (singleMatch) {
    const sessionId = singleMatch[1];
    const session = liveSessions.get(sessionId);
    if (!session) {
      liveError(json, "not_found", "No such interview session.", 404);
      return true;
    }
    if (req.method === "GET") {
      json(session);
      return true;
    }
    if (req.method === "DELETE") {
      liveSessions.delete(sessionId);
      liveReports.delete(sessionId);
      res.writeHead(204);
      res.end();
      return true;
    }
  }

  return false;
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, "http://127.0.0.1");
  const chunks = [];
  for await (const chunk of req) chunks.push(typeof chunk === "string" ? Buffer.from(chunk) : chunk);
  const rawBuf = Buffer.concat(chunks);
  const isBinaryAudio =
    req.headers["content-type"]?.includes("application/octet-stream") ||
    url.pathname.endsWith("/audio");
  const body = rawBuf.length
    ? (isBinaryAudio ? { byteLength: rawBuf.length } : JSON.parse(rawBuf.toString("utf8")))
    : null;
  const key = `${req.method} ${url.pathname}`;
  const json = (value, status = 200) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  if (key === "POST /__reset") {
    applications = []; evidence = emptyEvidence();
    rescorePending = false; crawlPending = false; crawlPaused = false;
    workerControls = { crawler_paused: false, enabled_kinds: [...defaultWorkerKinds], available_kinds: [...defaultWorkerKinds], max_workers: 1, alive_workers: 1 };
    resetLiveInterview();
    calls = [];
    return json({ ok: true });
  }
  if (key === "GET /__calls") return json(calls);
  if (key === "POST /__table-fixtures") {
    applications = [
      { id: "synthetic-application", candidate_id: candidateId, profile_id: profileId, url: match.url, ats: "greenhouse", status: "submitted", outcome: "interview", created_at: "2026-01-12T00:00:00Z", updated_at: "2026-01-14T00:00:00Z", failure_reason: null },
      { id: "synthetic-second", candidate_id: candidateId, profile_id: profileId, url: "https://alpha.example/jobs/platform", ats: "lever", status: "submitted", outcome: "rejected", created_at: "2026-01-10T00:00:00Z", updated_at: "2026-01-15T00:00:00Z", failure_reason: null },
    ];
    return json({ ok: true });
  }
  if (key === "POST /__live-review-mode") {
    liveReviewMode = {
      unreachable: Boolean(body?.unreachable),
      delayMs: Math.max(0, Number(body?.delayMs ?? 0)),
    };
    return json(liveReviewMode);
  }
  calls.push({ method: req.method, path: url.pathname, query: url.search, body });
  if (key === "GET /health") return json({ status: "ok", api: "ok", database: "ok" });
  if (key === "GET /chat/defaults") return json({ provider: "ollama" });
  if (key === "GET /candidates") return json([{ id: candidateId, full_name: "Alex Rivera", email: "alex@example.com" }]);
  if (key === "GET /profiles") return json([profile]);
  if (key === `PATCH /profiles/${profileId}`) return json({ ...profile, ...body });
  if (key === "GET /resumes") return json([resume]);
  if (key === `GET /resumes/${resumeId}/parsed`) return json({ id: resumeId, version: 1, contact: parsed.contact, sections: { skills: 1 }, line_count: 3, parsed, layout: null });
  if (key === "GET /projects") return json([]);
  if (key === "GET /projects/entries") return json({ resume_id: resumeId, entries: [], projects: [] });
  if (key === "GET /applications") return json(applications);
  if (key === "POST /applications") {
    const app = { ...body, id: "synthetic-application", status: "queued", updated_at: now, created_at: now, outcome: null, questions_json: [], review_json: {}, failure_reason: null };
    applications.push(app); return json(app, 201);
  }
  if (key === "GET /matches") return json(url.searchParams.get("keywords") === "no-such-role" ? [] : [match]);
  if (key === "GET /matches/summary") return json({ total: 1, undecided: 1, interested: 0 });
  if (key === "GET /matches/calibration") return json({ decided: 0, enough_data: false });
  if (key === "GET /search-preferences/default") return json({ name: "default", filters: {} });
  if (key === "GET /analytics/digest") return json({ window_days: 7, postings_seen: 1, applications_created: 0, applications_submitted: 0, replies_received: 0, awaiting_review: 0, follow_ups_due: 0, quiet_week: true });
  if (["GET /inbox", "GET /inbox/unrouted", "GET /tasks"].includes(key)) return json([]);
  if (key === "GET /companies/status") return json({ companies_total: 0 });
  if (key === "GET /setup/status") return json({ overall: "ok", generated_at: now, items: [] });
  if (key === "GET /crawl/status") return json({ running: false, pending: crawlPending ? 1 : 0, stalled: crawlPending && !crawlPaused, paused: crawlPaused, last_finished_at: null, last_status: null, newest_posting_at: now, backlog: [] });
  if (key === "POST /crawl") { crawlPending = true; crawlPaused = false; workerControls.crawler_paused = false; return json({ queued: true, already_waiting: 0, worker_alive: false, paused: false }); }
  if (key === "POST /crawl/pause") { crawlPaused = true; workerControls.crawler_paused = true; return json({ paused: true, cancelled: 0, worker_alive: true }); }
  if (key === "POST /crawl/resume") { crawlPaused = false; crawlPending = true; workerControls.crawler_paused = false; return json({ queued: true, already_waiting: 0, worker_alive: true, paused: false }); }
  if (key === "POST /crawl/stop") { const cancelled = crawlPending ? 2 : 0; crawlPending = false; crawlPaused = true; workerControls.crawler_paused = true; return json({ paused: true, cancelled, worker_alive: true }); }
  if (key === "GET /crawl/controls") return json(workerControls);
  if (key === "PUT /crawl/controls") {
    workerControls = {
      ...workerControls,
      ...(body.crawler_paused !== undefined ? { crawler_paused: body.crawler_paused } : {}),
      ...(body.enabled_kinds !== undefined ? { enabled_kinds: body.enabled_kinds } : {}),
      ...(body.max_workers !== undefined ? { max_workers: body.max_workers } : {}),
    };
    crawlPaused = workerControls.crawler_paused;
    return json(workerControls);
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
    return json({ resume: { ...resume, id: "00000000-0000-4000-8000-000000000004", version: 2, is_default: false }, adopted: body.adopt }, 201);
  }
  if (key === "POST /chat/stream") {
    res.writeHead(200, { "Content-Type": "application/x-ndjson" });
    res.end(JSON.stringify({ type: "done", reply: gapReply }) + "\n"); return;
  }
  if (key === "POST /chat/gap-jobs") {
    return json({ skill: body.skill, jobs: body.posting_ids.map((id) => gapJob(id, id === gapIds[12] ? "closed" : "current")) });
  }
  if (await handleInterviewLive(req, res, url, rawBuf, body, json)) return;
  console.error(`Unexpected mock API request: ${key}`);
  json({ error: { code: "not_found", message: `No synthetic fixture for ${key}` } }, 404);
});
server.listen(Number(process.env.E2E_API_PORT ?? 18321), "127.0.0.1");
