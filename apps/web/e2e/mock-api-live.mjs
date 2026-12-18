// Stateful loopback mock routes for `/interview/live/*` used by Playwright E2E specs.
import { createHash } from "node:crypto";

const LIVE_READINESS = {
  whisper_model: "base.en",
  whisper_loaded: true,
  ffmpeg: true,
  kaggle_state: "ready",
  remote_available: true,
  disclosure: {
    provider: "kaggle",
    sends: [
      "The job posting's title and description, when the interview is started from an application: once, at the start, to write up to three questions from it.",
    ],
    never_sends: [
      "Your answers during the interview (follow-ups are worded on this machine)",
      "Raw microphone audio or camera video",
      "Saved salary expectations, work authorization, or recruiter emails",
    ],
  },
  review_disclosure: {
    provider: "kaggle",
    sends: [
      "only the answers you tick, exactly as shown",
      "the question each ticked answer replied to, when it is from the question bank",
    ],
    never_sends: [
      "answers you leave unticked",
      "audio or video",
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
  const hasPostingQuestion = session.turns.some((t) => "kind" in t && t.source === "posting");
  return {
    session_id: session.id,
    questions,
    totals,
    next_steps: nextSteps,
    used_remote_ai: hasPostingQuestion,
  };
}

function classifyLiveFlagReason(text) {
  if (/\b(salary|pay|compensation|bonus|\$\d)\b/i.test(text)) return "pay";
  if (/\b(visa|sponsorship|work authorization|h-?1b|opt|cpt|green card)\b/i.test(text)) {
    return "work_authorization";
  }
  if (/\b(job history|employment history|previous employer|worked at)\b/i.test(text)) {
    return "employment_history";
  }
  return null;
}

function redactPreviewText(text) {
  return text.replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, "[EMAIL]");
}

function computePreviewRevision(question, answer) {
  const digest = createHash("sha256")
    .update(JSON.stringify({ question, answer }))
    .digest("hex");
  return `rev-${digest.slice(0, 16)}`;
}

function buildPreviewItem(turn, qTurn) {
  const rawQuestion = qTurn && qTurn.source === "bank" ? qTurn.text : null;
  const question = rawQuestion === null ? null : redactPreviewText(rawQuestion);
  const answer = redactPreviewText(turn.text);
  const flagReason = classifyLiveFlagReason(turn.text);
  return {
    answer_id: turn.answer_id,
    question_seq: turn.question_seq,
    question,
    answer,
    revision: computePreviewRevision(question, answer),
    flagged: flagReason !== null,
    flag_reason: flagReason,
  };
}

function liveBuildReviewPreview(session) {
  const questionsBySeq = new Map();
  for (const turn of session.turns) {
    if ("kind" in turn) questionsBySeq.set(turn.seq, turn);
  }
  const items = [];
  for (const turn of session.turns) {
    if (!("answer_id" in turn)) continue;
    items.push(buildPreviewItem(turn, questionsBySeq.get(turn.question_seq)));
  }
  return {
    items,
    disclosure: LIVE_READINESS.review_disclosure,
  };
}

export function createLiveInterviewHandler(now) {
  let liveSessionCounter = 0;
  let liveSessions = new Map();
  let liveAudioBuffers = new Map();
  let liveClosedAnswers = new Set();
  let liveReports = new Map();
  let practiceQueues = new Map();
  let liveDeliveryProvider = null;
  let liveReviewMode = {
    unreachable: false,
    delayMs: 0,
    noAdmissibleNotesAll: false,
    noAdmissibleNotesIds: [],
  };

  function reset() {
    liveSessionCounter = 0;
    liveSessions = new Map();
    liveAudioBuffers = new Map();
    liveClosedAnswers = new Set();
    liveReports = new Map();
    practiceQueues = new Map();
    liveReviewMode = {
      unreachable: false,
      delayMs: 0,
      noAdmissibleNotesAll: false,
      noAdmissibleNotesIds: [],
    };
  }

  function setReviewMode(body) {
    liveReviewMode = {
      unreachable: Boolean(body?.unreachable),
      delayMs: Math.max(0, Number(body?.delayMs ?? 0)),
      noAdmissibleNotesAll: Boolean(body?.noAdmissibleNotesAll),
      noAdmissibleNotesIds: Array.isArray(body?.noAdmissibleNotesIds)
        ? body.noAdmissibleNotesIds.map(String)
        : [],
    };
    return liveReviewMode;
  }

  function setLiveDeliveryProvider(provider) {
    liveDeliveryProvider = provider;
  }

  function createPracticeSession({ questions, difficulty = "adaptive", durationMinutes = 15 }) {
    liveSessionCounter += 1;
    const id = `00000000-0000-4000-8500-${String(liveSessionCounter).padStart(12, "0")}`;
    const first = questions[0];
    const createdAt = new Date(Date.parse(now) + liveSessionCounter * 1000).toISOString();
    const session = {
      id,
      config: {
        interview_type: first?.interview_type ?? "behavioral",
        difficulty,
        duration_minutes: durationMinutes,
        interviewer: "neutral",
        mode: "mock",
        feedback: "minimal",
        application_id: null,
        plan_id: null,
        resume_id: null,
        remote_ai: false,
      },
      state: "active",
      elapsed_s: 0,
      remaining_s: durationMinutes * 60,
      current_difficulty: difficulty === "adaptive" ? "medium" : difficulty,
      turns: [],
      checkpoint: { phase: "THINKING", open_answer_id: null },
      created_at: createdAt,
      started_at: createdAt,
      finished_at: null,
    };
    liveSessions.set(id, session);
    practiceQueues.set(id, questions);
    return session;
  }

  async function handle(req, res, url, rawBuf, body, json) {
    const pathname = url.pathname;
    if (!pathname.startsWith("/interview/live")) return false;

    if (req.method === "GET" && pathname === "/interview/live/readiness") {
      json(LIVE_READINESS);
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
        const stableText = entry.seqs.size > 1 ? "I led the database migration" : "";
        const reading = liveDeliveryProvider?.();
        let text = "I led the database migration";
        if (stableText) {
          text = reading
            ? `${stableText} and, um, reduced query latency by forty percent while keeping every customer online throughout the gradual production rollout.`
            : `${stableText} and reduced query latency by forty percent.`;
        }
        const words = text.split(" ").length;
        json({
          answer_id: answerId,
          seq: entry.maxSeq,
          text,
          stable_text: stableText,
          audio_s: audioS,
          live: reading && words >= 15 ? { ...reading, words } : null,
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
      session.remaining_s = Math.max(
        0,
        Number((session.config.duration_minutes * 60 - session.elapsed_s).toFixed(1)),
      );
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

    const previewMatch = pathname.match(/^\/interview\/live\/sessions\/([^/]+)\/review\/preview$/);
    if (req.method === "GET" && previewMatch) {
      const [, sessionId] = previewMatch;
      const session = liveSessions.get(sessionId);
      if (!session) {
        liveError(json, "not_found", "No such interview session.", 404);
        return true;
      }
      if (session.state !== "completed") {
        liveError(
          json,
          "invalid_state",
          "Review preview is available only after the session finishes.",
          409,
        );
        return true;
      }
      json(liveBuildReviewPreview(session));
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
          liveError(
            json,
            "invalid_state",
            "Report is available only after the session finishes.",
            409,
          );
          return true;
        }
        const report = liveReports.get(sessionId) ?? liveBuildReport(session);
        liveReports.set(sessionId, report);
        json(report);
        return true;
      }

      if (req.method === "POST" && sub === "review") {
        if (session.state !== "completed") {
          liveError(
            json,
            "invalid_state",
            "Session review is available only after the session finishes.",
            409,
          );
          return true;
        }
        if (body?.consent !== true) {
          liveError(
            json,
            "invalid_request",
            "Explicit consent: true is required to review with Kaggle.",
            400,
          );
          return true;
        }
        const rawAnswers = body?.answers;
        if (!Array.isArray(rawAnswers) || rawAnswers.length < 1 || rawAnswers.length > 100) {
          liveError(json, "invalid_request", "Provide between 1 and 100 answers to review.", 400);
          return true;
        }
        const turnsByAnswerId = new Map();
        const questionsBySeq = new Map();
        for (const turn of session.turns) {
          if ("kind" in turn) questionsBySeq.set(turn.seq, turn);
          if ("answer_id" in turn) turnsByAnswerId.set(turn.answer_id, turn);
        }
        const seenIds = new Set();
        const approvedTurns = [];
        for (const entry of rawAnswers) {
          const id = entry?.answer_id;
          const revision = entry?.revision;
          if (!id || typeof revision !== "string" || revision.length === 0) {
            liveError(
              json,
              "invalid_request",
              "Each answer must include answer_id and revision.",
              400,
            );
            return true;
          }
          if (seenIds.has(id)) {
            liveError(json, "invalid_request", "each answer may be approved once", 400);
            return true;
          }
          seenIds.add(id);
          const turn = turnsByAnswerId.get(id);
          if (!turn) {
            liveError(json, "invalid_request", `Unknown answer_id: ${id}`, 400);
            return true;
          }
          const current = buildPreviewItem(turn, questionsBySeq.get(turn.question_seq));
          if (current.revision !== revision) {
            liveError(
              json,
              "invalid_state",
              "An answer changed since you previewed it; nothing was sent.",
              409,
            );
            return true;
          }
          approvedTurns.push(turn);
        }
        if (liveReviewMode.delayMs > 0) {
          await new Promise((resolve) => setTimeout(resolve, liveReviewMode.delayMs));
        }
        if (liveReviewMode.unreachable) {
          liveError(
            json,
            "internal_error",
            "Kaggle notebook is unreachable; nothing was saved.",
            500,
          );
          return true;
        }
        const report = liveReports.get(sessionId) ?? liveBuildReport(session);
        const noAdmissibleSet = new Set(liveReviewMode.noAdmissibleNotesIds);
        const reviewed = [];
        const skipped = [];
        for (const turn of approvedTurns) {
          const item = report.questions.find((q) => q.question_seq === turn.question_seq);
          if (!item || !item.answer) continue;
          if (item.notes.some((note) => note.source === "model")) {
            skipped.push({ answer_id: turn.answer_id, reason: "already_reviewed" });
            continue;
          }
          if (liveReviewMode.noAdmissibleNotesAll || noAdmissibleSet.has(turn.answer_id)) {
            skipped.push({ answer_id: turn.answer_id, reason: "no_admissible_notes" });
            continue;
          }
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
              detail:
                "Open with the impact, explain how you isolated the cause, and end with the verified metric.",
            },
          ];
          reviewed.push(turn.answer_id);
        }
        if (reviewed.length > 0) {
          report.used_remote_ai = true;
        }
        liveReports.set(sessionId, report);
        json({ report, reviewed, skipped });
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
        const practiceQueue = practiceQueues.get(sessionId);
        if (practiceQueue) {
          const picked = practiceQueue[askedCount];
          const nextTurn = picked
            ? { seq: session.turns.length, kind: "question", question_key: picked.key, text: picked.text, topic: picked.topic, difficulty: picked.difficulty, source: "bank", created_at: now }
            : { seq: session.turns.length, kind: "closing", question_key: "closing-wrap", text: "That wraps up your selected practice questions.", topic: "closing", difficulty: session.current_difficulty, source: "bank", created_at: now };
          session.turns.push(nextTurn);
          json(nextTurn);
          return true;
        }
        const isClosing = session.remaining_s < 90;
        const usePostingQuestion =
          !isClosing &&
          askedCount === 0 &&
          Boolean(session.config.application_id) &&
          Boolean(session.config.remote_ai);
        const useProjectQuestion = !isClosing && askedCount === 1;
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
          source: isClosing
            ? "bank"
            : usePostingQuestion
              ? "posting"
              : useProjectQuestion
                ? "project"
                : "bank",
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

  return { reset, setReviewMode, setLiveDeliveryProvider, createPracticeSession, handle };
}
