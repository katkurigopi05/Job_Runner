import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  INTERVIEWER_SOURCE_LABELS,
  InterviewLiveApiError,
  NOTE_SOURCE_LABELS,
  fetchReviewPreview,
  requestSessionReview,
} from "../src/lib/interview-live.ts";
import {
  DEFAULT_REVIEW_DISCLOSURE,
  FLAG_REASON_LABELS,
  MODEL_NOTE_CATEGORIES,
  REVIEW_SKIP_LABELS,
  STALE_REVIEW_MESSAGE,
  allAnswersReviewed,
  applyReviewResult,
  formatSendAnswersLabel,
  hasModelReviewNotes,
  initialSelectedAnswerIds,
  isPreviewItemReviewed,
  orderedApprovedAnswers,
  partitionQuestionNotes,
  reconcileSelectionOnReload,
  submitApprovedReview,
  toggleAnswerSelection,
} from "../src/lib/interview-live-review.ts";

function makeItem(overrides) {
  return {
    answer_id: "ans-1",
    question_seq: 0,
    question: "Tell me about a production bug.",
    answer: "I isolated a slow query.",
    revision: "rev-aaa111",
    flagged: false,
    flag_reason: null,
    ...overrides,
  };
}

function makeReport(overrides = {}) {
  return {
    session_id: "sess-1",
    questions: [
      {
        question_seq: 0,
        question: "Tell me about a production bug.",
        answer: "I isolated a slow query.",
        metrics: null,
        notes: [{ source: "rules", category: "relevance", status: "pass", detail: "On topic." }],
      },
    ],
    totals: null,
    next_steps: [],
    used_remote_ai: false,
    ...overrides,
  };
}

describe("Per-answer Kaggle review helpers and revision binding", () => {
  it("labels posting questions, model notes, flag reasons, skip reasons, and stale message", () => {
    assert.equal(INTERVIEWER_SOURCE_LABELS.posting, "From the posting");
    assert.equal(NOTE_SOURCE_LABELS.model, "Remote AI");
    assert.deepEqual([...MODEL_NOTE_CATEGORIES], ["depth", "relevance", "answered", "outline"]);
    assert.deepEqual(FLAG_REASON_LABELS, {
      pay: "looks like it mentions pay",
      work_authorization: "work authorization",
      employment_history: "job history",
    });
    assert.equal(
      REVIEW_SKIP_LABELS.no_admissible_notes,
      "Kaggle returned nothing usable for this answer",
    );
    assert.equal(STALE_REVIEW_MESSAGE, "An answer changed since you looked; please check again.");
  });

  it("pre-unticks flagged answers and attaches each ticked answer's preview revision", () => {
    const items = [
      makeItem({ answer_id: "ans-unflagged", revision: "rev-1" }),
      makeItem({
        answer_id: "ans-pay",
        question_seq: 2,
        question: null,
        answer: "My salary target is 175k.",
        revision: "rev-2",
        flagged: true,
        flag_reason: "pay",
      }),
      makeItem({
        answer_id: "ans-visa",
        question_seq: 4,
        revision: "rev-3",
        flagged: true,
        flag_reason: "work_authorization",
      }),
      makeItem({
        answer_id: "ans-history",
        question_seq: 6,
        revision: "rev-4",
        flagged: true,
        flag_reason: "employment_history",
      }),
    ];

    const initial = initialSelectedAnswerIds(items, null);
    assert.deepEqual(initial, ["ans-unflagged"]);
    assert.deepEqual(orderedApprovedAnswers(items, initial, null), [
      { answer_id: "ans-unflagged", revision: "rev-1" },
    ]);

    const toggled = toggleAnswerSelection(
      toggleAnswerSelection(initial, "ans-unflagged", false),
      "ans-pay",
      true,
    );
    assert.deepEqual(orderedApprovedAnswers(items, toggled, null), [
      { answer_id: "ans-pay", revision: "rev-2" },
    ]);
    assert.equal(formatSendAnswersLabel(0), "Send 0 answers to Kaggle");
    assert.equal(formatSendAnswersLabel(1), "Send 1 answer to Kaggle");
    assert.equal(formatSendAnswersLabel(2), "Send 2 answers to Kaggle");
  });

  it("marks an answer done only when reviewed or already_reviewed; no_admissible_notes stays selectable", () => {
    const result = {
      report: makeReport({ used_remote_ai: true }),
      reviewed: ["ans-1"],
      skipped: [
        { answer_id: "ans-2", reason: "no_admissible_notes" },
        { answer_id: "ans-3", reason: "already_reviewed" },
      ],
    };

    const applied = applyReviewResult(
      {
        doneIds: new Set(),
        selectedIds: ["ans-1", "ans-2", "ans-3"],
        skipReasons: {},
      },
      result,
    );

    assert.equal(applied.nextDoneIds.has("ans-1"), true);
    assert.equal(applied.nextDoneIds.has("ans-2"), false);
    assert.equal(applied.nextDoneIds.has("ans-3"), true);
    assert.deepEqual(applied.nextSelectedIds, ["ans-2"]);
    assert.deepEqual(applied.nextSkipReasons, { "ans-2": "no_admissible_notes" });
    assert.equal(applied.notice, null);

    // When nothing was reviewed, report a clear notice and keep skipped answer selectable.
    const emptyReview = applyReviewResult(
      {
        doneIds: new Set(),
        selectedIds: ["ans-2"],
        skipReasons: {},
      },
      {
        report: makeReport(),
        reviewed: [],
        skipped: [{ answer_id: "ans-2", reason: "no_admissible_notes" }],
      },
    );
    assert.equal(emptyReview.nextDoneIds.has("ans-2"), false);
    assert.deepEqual(emptyReview.nextSelectedIds, ["ans-2"]);
    assert.equal(emptyReview.nextSkipReasons["ans-2"], "no_admissible_notes");
    assert.equal(emptyReview.notice, "No answers were reviewed.");

    // Already-reviewed skips only report no new answers reviewed and mark done.
    const alreadyOnly = applyReviewResult(
      { doneIds: new Set(), selectedIds: ["ans-3"], skipReasons: {} },
      {
        report: makeReport(),
        reviewed: [],
        skipped: [{ answer_id: "ans-3", reason: "already_reviewed" }],
      },
    );
    assert.equal(alreadyOnly.nextDoneIds.has("ans-3"), true);
    assert.deepEqual(alreadyOnly.nextSelectedIds, []);
    assert.match(alreadyOnly.notice ?? "", /No new answers were reviewed/i);
  });

  it("submitApprovedReview sends revisions and reloads preview on invalid_state", async () => {
    const sentPayloads = [];
    const previewCalls = [];
    const freshPreview = {
      items: [
        makeItem({
          answer_id: "ans-1",
          answer: "I need visa sponsorship. UnseenStaleApprovalCanary.",
          revision: "rev-new-222",
          flagged: true,
          flag_reason: "work_authorization",
        }),
      ],
      disclosure: DEFAULT_REVIEW_DISCLOSURE,
    };

    const staleOutcome = await submitApprovedReview({
      sessionId: "sess-1",
      approvedAnswers: [{ answer_id: "ans-1", revision: "rev-old-111" }],
      previousItems: [makeItem({ answer_id: "ans-1", revision: "rev-old-111" })],
      report: makeReport(),
      doneIds: new Set(),
      selectedIds: ["ans-1"],
      skipReasons: {},
      requestReview: async (_sessionId, payload) => {
        sentPayloads.push(payload);
        throw new InterviewLiveApiError("Answer changed.", 409, "invalid_state");
      },
      fetchPreview: async (sessionId) => {
        previewCalls.push(sessionId);
        return freshPreview;
      },
    });

    assert.deepEqual(sentPayloads, [
      { consent: true, answers: [{ answer_id: "ans-1", revision: "rev-old-111" }] },
    ]);
    assert.deepEqual(previewCalls, ["sess-1"]);
    assert.equal(staleOutcome.kind, "stale");
    assert.equal(staleOutcome.message, "An answer changed since you looked; please check again.");
    assert.deepEqual(staleOutcome.preview, freshPreview);
    // Newly flagged edited answer starts unticked after preview reload.
    assert.deepEqual(staleOutcome.nextSelectedIds, []);
  });

  it("reconcileSelectionOnReload keeps unticked unticked, unticks changed/new/flagged, keeps unchanged ticked", async () => {
    const prevItems = [
      makeItem({ answer_id: "ans-changed-unflagged", revision: "rev-a1", flagged: false }),
      makeItem({ answer_id: "ans-unchanged-unticked", revision: "rev-b1", flagged: false }),
      makeItem({ answer_id: "ans-unchanged-ticked", revision: "rev-c1", flagged: false }),
      makeItem({ answer_id: "ans-flagged-ticked", revision: "rev-d1", flagged: true, flag_reason: "pay" }),
    ];
    // Owner ticked A, C, and D, and explicitly unticked B.
    const prevSelected = ["ans-changed-unflagged", "ans-unchanged-ticked", "ans-flagged-ticked"];

    const freshItems = [
      makeItem({ answer_id: "ans-changed-unflagged", revision: "rev-a2", flagged: false }),
      makeItem({ answer_id: "ans-unchanged-unticked", revision: "rev-b1", flagged: false }),
      makeItem({ answer_id: "ans-unchanged-ticked", revision: "rev-c1", flagged: false }),
      makeItem({ answer_id: "ans-flagged-ticked", revision: "rev-d1", flagged: true, flag_reason: "pay" }),
      makeItem({ answer_id: "ans-new-unflagged", revision: "rev-e1", flagged: false }),
    ];

    const reconciled = reconcileSelectionOnReload(prevItems, prevSelected, freshItems, null);
    assert.deepEqual(reconciled, ["ans-unchanged-ticked"]);

    // Also verify end-to-end through submitApprovedReview on invalid_state.
    const outcome = await submitApprovedReview({
      sessionId: "sess-1",
      approvedAnswers: [
        { answer_id: "ans-changed-unflagged", revision: "rev-a1" },
        { answer_id: "ans-unchanged-ticked", revision: "rev-c1" },
      ],
      previousItems: prevItems,
      report: makeReport(),
      doneIds: new Set(),
      selectedIds: prevSelected,
      skipReasons: {},
      requestReview: async () => {
        throw new InterviewLiveApiError("Answer changed.", 409, "invalid_state");
      },
      fetchPreview: async () => ({ items: freshItems, disclosure: DEFAULT_REVIEW_DISCLOSURE }),
    });
    assert.equal(outcome.kind, "stale");
    assert.deepEqual(outcome.nextSelectedIds, ["ans-unchanged-ticked"]);
  });

  it("marks already-reviewed answers as done and keeps them excluded from approved list", () => {
    const items = [
      makeItem({ answer_id: "ans-1", question_seq: 0, revision: "rev-1" }),
      makeItem({ answer_id: "ans-2", question_seq: 2, question: null, answer: "A2", revision: "rev-2" }),
    ];
    const partialReport = makeReport({
      used_remote_ai: true,
      questions: [
        {
          question_seq: 0,
          question: "Q1",
          answer: "A1",
          metrics: null,
          notes: [{ source: "model", category: "depth", status: "pass", detail: "Clear depth." }],
        },
        {
          question_seq: 2,
          question: "Q2",
          answer: "A2",
          metrics: null,
          notes: [{ source: "rules", category: "relevance", status: "pass", detail: "On topic." }],
        },
      ],
    });

    assert.equal(hasModelReviewNotes(partialReport), true);
    assert.equal(allAnswersReviewed(partialReport), false);
    assert.equal(isPreviewItemReviewed(items[0], partialReport), true);
    assert.equal(isPreviewItemReviewed(items[1], partialReport), false);
    assert.deepEqual(initialSelectedAnswerIds(items, partialReport), ["ans-2"]);
    assert.deepEqual(orderedApprovedAnswers(items, ["ans-1", "ans-2"], partialReport), [
      { answer_id: "ans-2", revision: "rev-2" },
    ]);
  });

  it("partitions outline notes from regular notes", () => {
    const notes = [
      { source: "measured", category: "delivery", status: "pass", detail: "40 words." },
      { source: "model", category: "depth", status: "warn", detail: "Add verification detail." },
      { source: "model", category: "outline", status: "warn", detail: "State impact, cause, result." },
    ];
    const { regularNotes, outlines } = partitionQuestionNotes(notes);
    assert.deepEqual(
      regularNotes.map((n) => n.category),
      ["delivery", "depth"],
    );
    assert.deepEqual(
      outlines.map((n) => n.detail),
      ["State impact, cause, result."],
    );
  });

  it("refuses non-true consent, empty answers, missing revision, and duplicate ids without fetch", async () => {
    const originalFetch = globalThis.fetch;
    let calls = 0;
    globalThis.fetch = async () => {
      calls += 1;
      throw new Error("should not be called");
    };
    try {
      await assert.rejects(
        () =>
          requestSessionReview("sess-1", {
            consent: false,
            answers: [{ answer_id: "ans-1", revision: "rev-1" }],
          }),
        (err) => err instanceof InterviewLiveApiError && err.status === 400,
      );
      await assert.rejects(
        () => requestSessionReview("sess-1", { consent: true, answers: [] }),
        (err) => err instanceof InterviewLiveApiError && err.status === 400,
      );
      await assert.rejects(
        () =>
          requestSessionReview("sess-1", {
            consent: true,
            answers: [{ answer_id: "ans-1", revision: "" }],
          }),
        (err) => err instanceof InterviewLiveApiError && err.status === 400,
      );
      await assert.rejects(
        () =>
          requestSessionReview("sess-1", {
            consent: true,
            answers: [
              { answer_id: "ans-1", revision: "rev-1" },
              { answer_id: "ans-1", revision: "rev-1" },
            ],
          }),
        (err) => err instanceof InterviewLiveApiError && err.status === 400,
      );
      assert.equal(calls, 0);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("fetchReviewPreview uses GET and requestSessionReview posts {consent: true, answers} and returns ReviewResult", async (t) => {
    // These are the browser's calls: it goes through the same-origin proxy.
    globalThis.window = globalThis;
    t.after(() => { delete globalThis.window; });
    const originalFetch = globalThis.fetch;
    const requests = [];
    globalThis.fetch = async (url, init) => {
      requests.push({ url: String(url), method: init?.method ?? "GET", body: init?.body });
      if (String(url).endsWith("/review/preview")) {
        return new Response(
          JSON.stringify({ items: [], disclosure: DEFAULT_REVIEW_DISCLOSURE }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          report: makeReport({ used_remote_ai: true }),
          reviewed: ["ans-1"],
          skipped: [{ answer_id: "ans-2", reason: "no_admissible_notes" }],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };
    try {
      await fetchReviewPreview("sess-1");
      assert.equal(requests[0].method, "GET");
      assert.equal(requests[0].url, "/api/interview/live/sessions/sess-1/review/preview");

      const result = await requestSessionReview("sess-1", {
        consent: true,
        answers: [
          { answer_id: "ans-1", revision: "rev-1" },
          { answer_id: "ans-2", revision: "rev-2" },
        ],
      });
      assert.equal(requests[1].method, "POST");
      assert.equal(requests[1].url, "/api/interview/live/sessions/sess-1/review");
      assert.deepEqual(JSON.parse(String(requests[1].body)), {
        consent: true,
        answers: [
          { answer_id: "ans-1", revision: "rev-1" },
          { answer_id: "ans-2", revision: "rev-2" },
        ],
      });
      assert.deepEqual(result.reviewed, ["ans-1"]);
      assert.deepEqual(result.skipped, [{ answer_id: "ans-2", reason: "no_admissible_notes" }]);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});
