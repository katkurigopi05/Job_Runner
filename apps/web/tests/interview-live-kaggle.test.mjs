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
  allAnswersReviewed,
  formatSendAnswersLabel,
  hasModelReviewNotes,
  initialSelectedAnswerIds,
  isPreviewItemReviewed,
  orderedSelectedAnswerIds,
  partitionQuestionNotes,
  toggleAnswerSelection,
} from "../src/lib/interview-live-review.ts";

describe("Per-answer Kaggle review helpers and contract mirrors", () => {
  it("labels posting questions, model notes, and all three plain flag reasons", () => {
    assert.equal(INTERVIEWER_SOURCE_LABELS.posting, "From the posting");
    assert.equal(NOTE_SOURCE_LABELS.model, "Remote AI");
    assert.deepEqual([...MODEL_NOTE_CATEGORIES], ["depth", "relevance", "answered", "outline"]);
    assert.deepEqual(FLAG_REASON_LABELS, {
      pay: "looks like it mentions pay",
      work_authorization: "work authorization",
      employment_history: "job history",
    });
  });

  it("pre-unticks flagged answers and pre-ticks unflagged unreviewed answers", () => {
    const items = [
      {
        answer_id: "ans-unflagged",
        question_seq: 0,
        question: "Tell me about a production bug.",
        answer: "I isolated a slow query.",
        flagged: false,
        flag_reason: null,
      },
      {
        answer_id: "ans-pay",
        question_seq: 2,
        question: null,
        answer: "My salary target is 175k.",
        flagged: true,
        flag_reason: "pay",
      },
      {
        answer_id: "ans-visa",
        question_seq: 4,
        question: "Any logistics?",
        answer: "I need work authorization sponsorship.",
        flagged: true,
        flag_reason: "work_authorization",
      },
      {
        answer_id: "ans-history",
        question_seq: 6,
        question: "Walk through your roles.",
        answer: "I worked at Example Corp for two years.",
        flagged: true,
        flag_reason: "employment_history",
      },
    ];

    const initial = initialSelectedAnswerIds(items, null);
    assert.deepEqual(initial, ["ans-unflagged"]);

    // Owner can still tick a flagged answer and untick an unflagged one.
    const toggled = toggleAnswerSelection(
      toggleAnswerSelection(initial, "ans-unflagged", false),
      "ans-pay",
      true,
    );
    assert.deepEqual(orderedSelectedAnswerIds(items, toggled, null), ["ans-pay"]);
    assert.equal(formatSendAnswersLabel(0), "Send 0 answers to Kaggle");
    assert.equal(formatSendAnswersLabel(1), "Send 1 answer to Kaggle");
    assert.equal(formatSendAnswersLabel(2), "Send 2 answers to Kaggle");
  });

  it("marks already-reviewed answers as done and keeps them excluded from selection", () => {
    const items = [
      {
        answer_id: "ans-1",
        question_seq: 0,
        question: "Q1",
        answer: "Answer 1",
        flagged: false,
        flag_reason: null,
      },
      {
        answer_id: "ans-2",
        question_seq: 2,
        question: null,
        answer: "Answer 2",
        flagged: false,
        flag_reason: null,
      },
    ];
    const partialReport = {
      session_id: "sess-1",
      questions: [
        {
          question_seq: 0,
          question: "Q1",
          answer: "Answer 1",
          metrics: null,
          notes: [{ source: "model", category: "depth", status: "pass", detail: "Clear depth." }],
        },
        {
          question_seq: 2,
          question: "Q2",
          answer: "Answer 2",
          metrics: null,
          notes: [{ source: "rules", category: "relevance", status: "pass", detail: "On topic." }],
        },
      ],
      totals: null,
      next_steps: [],
      used_remote_ai: true,
    };

    assert.equal(hasModelReviewNotes(partialReport), true);
    assert.equal(allAnswersReviewed(partialReport), false);
    assert.equal(isPreviewItemReviewed(items[0], partialReport), true);
    assert.equal(isPreviewItemReviewed(items[1], partialReport), false);
    assert.deepEqual(initialSelectedAnswerIds(items, partialReport), ["ans-2"]);
    // Even if ans-1 were in selectedIds, orderedSelectedAnswerIds drops already-reviewed answers.
    assert.deepEqual(orderedSelectedAnswerIds(items, ["ans-1", "ans-2"], partialReport), ["ans-2"]);
  });

  it("partitions outline notes from regular notes", () => {
    const notes = [
      { source: "measured", category: "delivery", status: "pass", detail: "40 words." },
      { source: "model", category: "depth", status: "warn", detail: "Add verification detail." },
      { source: "model", category: "outline", status: "warn", detail: "State impact, cause, result." },
      { source: "model", category: "relevance", status: "pass", detail: "Addressed the prompt." },
    ];
    const { regularNotes, outlines } = partitionQuestionNotes(notes);
    assert.deepEqual(
      regularNotes.map((n) => n.category),
      ["delivery", "depth", "relevance"],
    );
    assert.deepEqual(
      outlines.map((n) => n.detail),
      ["State impact, cause, result."],
    );
  });

  it("exposes updated REVIEW_DISCLOSURE matching per-answer approval contract", () => {
    assert.equal(DEFAULT_REVIEW_DISCLOSURE.provider, "kaggle");
    assert.ok(
      DEFAULT_REVIEW_DISCLOSURE.sends.some((line) =>
        line.includes("only the answers you tick, exactly as shown"),
      ),
    );
    assert.ok(
      DEFAULT_REVIEW_DISCLOSURE.never_sends.some((line) =>
        line.includes("answers you leave unticked"),
      ),
    );
  });

  it("refuses to post review without true consent or with zero ticked answer_ids", async () => {
    const originalFetch = globalThis.fetch;
    let calls = 0;
    globalThis.fetch = async () => {
      calls += 1;
      throw new Error("should not be called");
    };
    try {
      await assert.rejects(
        () => requestSessionReview("sess-1", { consent: false, answer_ids: ["ans-1"] }),
        (err) => err instanceof InterviewLiveApiError && err.status === 400,
      );
      await assert.rejects(
        () => requestSessionReview("sess-1", { consent: true, answer_ids: [] }),
        (err) => err instanceof InterviewLiveApiError && err.status === 400,
      );
      assert.equal(calls, 0);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("fetchReviewPreview uses GET /review/preview and requestSessionReview posts only ticked answer_ids", async () => {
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
      if (requests.length === 2) {
        return new Response(
          JSON.stringify({
            session_id: "sess-1",
            questions: [],
            totals: null,
            next_steps: [],
            used_remote_ai: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          error: {
            code: "internal_error",
            message: "Kaggle notebook is unreachable; nothing was saved.",
          },
        }),
        { status: 500, headers: { "Content-Type": "application/json" } },
      );
    };
    try {
      await fetchReviewPreview("sess-1");
      assert.equal(requests.length, 1);
      assert.equal(requests[0].method, "GET");
      assert.equal(requests[0].url, "/api/interview/live/sessions/sess-1/review/preview");

      const ok = await requestSessionReview("sess-1", {
        consent: true,
        answer_ids: ["ans-1", "ans-3"],
      });
      assert.equal(ok.used_remote_ai, true);
      assert.equal(requests[1].method, "POST");
      assert.equal(requests[1].url, "/api/interview/live/sessions/sess-1/review");
      assert.deepEqual(JSON.parse(String(requests[1].body)), {
        consent: true,
        answer_ids: ["ans-1", "ans-3"],
      });

      await assert.rejects(
        () => requestSessionReview("sess-1", { consent: true, answer_ids: ["ans-1"] }),
        (err) =>
          err instanceof InterviewLiveApiError &&
          err.status === 500 &&
          err.message.includes("nothing was saved"),
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});
