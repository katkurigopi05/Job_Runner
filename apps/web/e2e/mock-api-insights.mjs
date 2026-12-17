// Deterministic loopback mock routes for Wave 2 interview insights:
//   GET  /interview/analytics
//   GET  /interview/questions
//   GET  /interview/learning
//   POST /interview/live/practice
//
// Plus `setMode` (wired to `POST /__live-insights-mode` in mock-api.mjs) to
// switch between populated and empty states and configure `PartialTranscript.live`.

function buildBankQuestions() {
  const specs = [
    ["beh-incident-1", "behavioral", "debugging", "medium", 2, "2026-01-14T10:15:00Z", "Tell me about a production bug you diagnosed and how you verified the fix."],
    ["beh-tradeoff-2", "behavioral", "architecture", "hard", 1, "2026-01-12T16:30:00Z", "Walk me through a technical trade-off you made under a tight deadline."],
    ["beh-collab-3", "behavioral", "collaboration", "easy", 0, null, "Describe a time you disagreed with a teammate on design and how you resolved it."],
    ["beh-ownership-4", "behavioral", "ownership", "medium", 3, "2026-01-15T09:00:00Z", "Share a time you took responsibility for an ambiguous project outside your team."],
    ["beh-mentoring-5", "behavioral", "mentoring", "easy", 1, "2026-01-10T11:20:00Z", "Tell me about a teammate you helped grow during a challenging sprint."],
    ["beh-failure-6", "behavioral", "resilience", "medium", 0, null, "Describe a release that missed expectations and what you changed afterward."],
    ["beh-priority-7", "behavioral", "prioritization", "medium", 2, "2026-01-11T14:00:00Z", "How did you push back when stakeholders asked for conflicting deadlines?"],
    ["beh-feedback-8", "behavioral", "collaboration", "easy", 0, null, "Tell me about difficult feedback you received and how you acted on it."],
    ["beh-ambiguity-9", "behavioral", "ownership", "hard", 1, "2026-01-09T17:45:00Z", "Describe a time you shipped a decision with incomplete requirements."],
    ["beh-scope-10", "behavioral", "prioritization", "medium", 0, null, "Give an example of cutting scope to protect reliability on launch day."],
    ["tech-indexing-11", "technical", "databases", "medium", 4, "2026-01-15T12:10:00Z", "How do you diagnose a slow query and decide whether to add a composite index?"],
    ["tech-caching-12", "technical", "caching", "medium", 1, "2026-01-13T08:40:00Z", "Compare write-through and cache-aside strategies for read-heavy endpoints."],
    ["tech-locks-13", "technical", "concurrency", "hard", 0, null, "How do you prevent race conditions when two workers claim the same queue item?"],
    ["tech-retries-14", "technical", "reliability", "medium", 2, "2026-01-14T15:00:00Z", "Explain exponential backoff with jitter and when you should stop retrying."],
    ["tech-idempotency-15", "technical", "apis", "medium", 0, null, "How do you make a payment or job-submission endpoint safely idempotent?"],
    ["tech-memory-16", "technical", "debugging", "hard", 1, "2026-01-08T13:25:00Z", "Walk through how you investigate a steady memory leak in a long-running service."],
    ["tech-testing-17", "technical", "testing", "easy", 0, null, "When do you prefer contract tests over full end-to-end tests?"],
    ["tech-migrations-18", "technical", "databases", "hard", 2, "2026-01-12T10:05:00Z", "How do you run a backward-compatible schema migration with zero downtime?"],
    ["sd-ratelimit-19", "system_design", "architecture", "hard", 1, "2026-01-13T18:00:00Z", "Design a distributed rate limiter that protects an API gateway from bursts."],
    ["sd-queue-20", "system_design", "reliability", "hard", 0, null, "Design a durable background job queue with retries, dead-lettering, and backoff."],
    ["sd-search-21", "system_design", "search", "medium", 0, null, "How would you design instant prefix search over one million job postings?"],
    ["sd-notify-22", "system_design", "architecture", "medium", 1, "2026-01-11T09:30:00Z", "Design a notification pipeline supporting email, webhook, and in-app delivery."],
    ["lead-vision-23", "leadership", "strategy", "hard", 0, null, "How have you aligned two engineering teams around a shared technical roadmap?"],
    ["lead-incident-24", "leadership", "debugging", "hard", 1, "2026-01-14T19:10:00Z", "Tell me about leading a high-severity outage bridge while keeping updates calm."],
    ["hm-impact-25", "hiring_manager", "ownership", "easy", 2, "2026-01-15T15:30:00Z", "Which project from the last year best shows how you operate autonomously?"],
  ];
  return specs.map(([key, interview_type, topic, difficulty, times_answered, last_answered_at, text]) => ({
    key,
    text,
    interview_type,
    topic,
    difficulty,
    times_answered,
    last_answered_at,
  }));
}

const BANK_QUESTIONS = buildBankQuestions();
const BANK_BY_KEY = new Map(BANK_QUESTIONS.map((q) => [q.key, q]));

const POPULATED_ANALYTICS = {
  sessions: 4,
  answers: 12,
  trend: [
    {
      session_id: "00000000-0000-4000-8600-000000000001",
      finished_at: "2026-01-09T12:00:00Z",
      interview_type: "behavioral",
      answers: 3,
      words_per_minute: 174,
      fillers_per_100_words: 5.4,
      star_complete_share: 0.33,
      answered_share: 0.75,
    },
    {
      session_id: "00000000-0000-4000-8600-000000000002",
      finished_at: "2026-01-11T12:00:00Z",
      interview_type: "technical",
      answers: 3,
      words_per_minute: null,
      fillers_per_100_words: null,
      star_complete_share: null,
      answered_share: 1.0,
    },
    {
      session_id: "00000000-0000-4000-8600-000000000003",
      finished_at: "2026-01-13T12:00:00Z",
      interview_type: "behavioral",
      answers: 3,
      words_per_minute: 158,
      fillers_per_100_words: 3.8,
      star_complete_share: 0.67,
      answered_share: 1.0,
    },
    {
      session_id: "00000000-0000-4000-8600-000000000004",
      finished_at: "2026-01-15T12:00:00Z",
      interview_type: "technical",
      answers: 3,
      words_per_minute: 146,
      fillers_per_100_words: 2.9,
      star_complete_share: null,
      answered_share: 0.9,
    },
  ],
  by_type: [
    {
      interview_type: "behavioral",
      sessions: 2,
      answers: 6,
      words_per_minute: 166,
      fillers_per_100_words: 4.6,
      answered_share: 0.88,
    },
    {
      interview_type: "technical",
      sessions: 2,
      answers: 6,
      words_per_minute: 146,
      fillers_per_100_words: 2.9,
      answered_share: 0.95,
    },
  ],
  weakest: [
    {
      category: "fillers",
      value: 4.6,
      target: "under 3.0 per 100 words",
      over_answers: 9,
    },
    {
      category: "star",
      value: 0.5,
      target: "at least 80% complete",
      over_answers: 6,
    },
    {
      category: "pace",
      value: 166,
      target: "120–155 WPM",
      over_answers: 9,
    },
  ],
};

const POPULATED_LEARNING = {
  focus: [
    {
      weakness: POPULATED_ANALYTICS.weakest[0],
      guidance:
        "Pause silently for half a beat instead of bridging sentences with filler words. Aim to finish each thought before starting the next.",
      practice: [BANK_BY_KEY.get("beh-collab-3"), BANK_BY_KEY.get("beh-failure-6")],
    },
    {
      weakness: POPULATED_ANALYTICS.weakest[1],
      guidance:
        "Close behavioral answers with a concrete result sentence stating what changed and how you verified it.",
      practice: [BANK_BY_KEY.get("beh-incident-1")],
    },
  ],
  note: null,
};

export const DEFAULT_LIVE_DELIVERY = {
  words: 24,
  words_per_minute: 148,
  pace: "good",
  filler_count: 1,
  fillers_per_100_words: 4.2,
  hint: "Steady pace — keep your sentences crisp.",
};

export function createInterviewInsightsHandler(liveInterview) {
  let mode = {
    emptyAnalytics: false,
    emptyQuestions: false,
    emptyLearning: false,
    liveDelivery: null,
  };

  function reset() {
    mode = {
      emptyAnalytics: false,
      emptyQuestions: false,
      emptyLearning: false,
      liveDelivery: null,
    };
  }

  function setMode(body) {
    mode = {
      emptyAnalytics: Boolean(body?.emptyAnalytics),
      emptyQuestions: Boolean(body?.emptyQuestions),
      emptyLearning: Boolean(body?.emptyLearning),
      liveDelivery: body?.liveDelivery === undefined ? mode.liveDelivery : body.liveDelivery,
    };
    return mode;
  }

  function getLiveDelivery() {
    return mode.liveDelivery ?? null;
  }

  function handle(req, url, body, json) {
    const pathname = url.pathname;

    if (req.method === "GET" && pathname === "/interview/analytics") {
      if (mode.emptyAnalytics) {
        json({ sessions: 0, answers: 0, trend: [], by_type: [], weakest: [] });
        return true;
      }
      json(POPULATED_ANALYTICS);
      return true;
    }

    if (req.method === "GET" && pathname === "/interview/questions") {
      if (mode.emptyQuestions) {
        json({ items: [], total: 0 });
        return true;
      }
      const type = url.searchParams.get("type")?.trim() ?? "";
      const topic = url.searchParams.get("topic")?.trim().toLowerCase() ?? "";
      const difficulty = url.searchParams.get("difficulty")?.trim() ?? "";
      const q = url.searchParams.get("q")?.trim().toLowerCase() ?? "";
      const limit = Math.min(100, Math.max(1, Number(url.searchParams.get("limit") ?? 20)));
      const offset = Math.max(0, Number(url.searchParams.get("offset") ?? 0));

      const filtered = BANK_QUESTIONS.filter((item) => {
        if (type && item.interview_type !== type) return false;
        if (difficulty && item.difficulty !== difficulty) return false;
        if (topic && !item.topic.toLowerCase().includes(topic)) return false;
        if (q && !item.text.toLowerCase().includes(q) && !item.topic.toLowerCase().includes(q)) {
          return false;
        }
        return true;
      });

      json({
        items: filtered.slice(offset, offset + limit),
        total: filtered.length,
      });
      return true;
    }

    if (req.method === "GET" && pathname === "/interview/learning") {
      if (mode.emptyLearning) {
        json({
          focus: [],
          note: "Complete at least 5 measured answers to generate a personalized learning plan.",
        });
        return true;
      }
      json(POPULATED_LEARNING);
      return true;
    }

    if (req.method === "POST" && pathname === "/interview/live/practice") {
      const keys = body?.question_keys;
      if (!Array.isArray(keys) || keys.length < 1 || keys.length > 10) {
        json(
          { error: { code: "invalid_request", message: "Choose between 1 and 10 question keys." } },
          400,
        );
        return true;
      }
      const resolved = [];
      for (const rawKey of keys) {
        const key = String(rawKey);
        const found = BANK_BY_KEY.get(key);
        if (!found) {
          json(
            { error: { code: "invalid_request", message: `Unknown question key: ${key}` } },
            400,
          );
          return true;
        }
        resolved.push(found);
      }
      const session = liveInterview.createPracticeSession({
        questions: resolved,
        difficulty: body?.difficulty ?? "adaptive",
        durationMinutes: Number(body?.duration_minutes ?? 15),
      });
      json(session, 201);
      return true;
    }

    return false;
  }

  return { reset, setMode, getLiveDelivery, handle };
}
