import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  DEFAULT_REVIEW_DISCLOSURE,
  INTERVIEWER_SOURCE_LABELS,
  InterviewLiveApiError,
  MODEL_NOTE_CATEGORIES,
  NOTE_SOURCE_LABELS,
  POSTING_DISCLOSURE_LINE,
  disclosureSendsForSetup,
  hasModelReviewNotes,
  partitionQuestionNotes,
  requestSessionReview,
} from "../src/lib/interview-live.ts";

describe("Kaggle additions helpers and contract mirrors", () => {
  it("labels posting questions as 'From the posting' and model notes as 'Remote AI'", () => {
    assert.equal(INTERVIEWER_SOURCE_LABELS.posting, "From the posting");
    assert.equal(NOTE_SOURCE_LABELS.model, "Remote AI");
    assert.deepEqual([...MODEL_NOTE_CATEGORIES], ["depth", "relevance", "answered", "outline"]);
  });

  it("shows the posting line in setup disclosure only when an application is chosen, without duplicates", () => {
    const baseDisclosure = {
      provider: "kaggle",
      sends: ["Answer transcript text"],
      never_sends: ["Audio or video"],
    };

    assert.deepEqual(
      disclosureSendsForSetup(baseDisclosure, { applicationSelected: false, remoteAi: true }),
      ["Answer transcript text"],
    );
    assert.deepEqual(
      disclosureSendsForSetup(baseDisclosure, { applicationSelected: true, remoteAi: true }),
      ["Answer transcript text", POSTING_DISCLOSURE_LINE],
    );

    const serverAlreadyHasPosting = {
      provider: "kaggle",
      sends: ["Answer transcript text", POSTING_DISCLOSURE_LINE],
      never_sends: ["Audio or video"],
    };
    assert.deepEqual(
      disclosureSendsForSetup(serverAlreadyHasPosting, { applicationSelected: true, remoteAi: true }),
      ["Answer transcript text", POSTING_DISCLOSURE_LINE],
    );
    assert.deepEqual(
      disclosureSendsForSetup(serverAlreadyHasPosting, { applicationSelected: false, remoteAi: true }),
      ["Answer transcript text"],
    );
  });

  it("partitions outline notes from regular measured, rules, and model notes", () => {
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

  it("detects whether a report already contains model review notes", () => {
    const localReport = {
      session_id: "sess-1",
      questions: [
        {
          question_seq: 0,
          question: "Tell me about a bug.",
          answer: "I traced a timeout.",
          metrics: null,
          notes: [{ source: "rules", category: "relevance", status: "pass", detail: "On topic." }],
        },
      ],
      totals: null,
      next_steps: [],
      used_remote_ai: false,
    };
    assert.equal(hasModelReviewNotes(localReport), false);

    const reviewedReport = {
      ...localReport,
      used_remote_ai: true,
      questions: [
        {
          ...localReport.questions[0],
          notes: [
            ...localReport.questions[0].notes,
            { source: "model", category: "depth", status: "warn", detail: "Add metric." },
          ],
        },
      ],
    };
    assert.equal(hasModelReviewNotes(reviewedReport), true);
  });

  it("exposes default REVIEW_DISCLOSURE sends and never_sends matching the contract", () => {
    assert.equal(DEFAULT_REVIEW_DISCLOSURE.provider, "kaggle");
    assert.ok(
      DEFAULT_REVIEW_DISCLOSURE.sends.some((line) => line.includes("each answer's transcript")),
    );
    assert.ok(
      DEFAULT_REVIEW_DISCLOSURE.never_sends.some((line) =>
        line.includes("work authorization, sponsorship, salary or employment history"),
      ),
    );
  });

  it("requestSessionReview refuses non-true consent without calling fetch", async () => {
    const originalFetch = globalThis.fetch;
    let called = false;
    globalThis.fetch = async () => {
      called = true;
      throw new Error("should not be called");
    };
    try {
      await assert.rejects(
        () => requestSessionReview("sess-1", { consent: false }),
        (err) => err instanceof InterviewLiveApiError && err.status === 400,
      );
      assert.equal(called, false);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("requestSessionReview sends POST /review with {consent: true} and surfaces unreachable errors", async () => {
    const originalFetch = globalThis.fetch;
    const requests = [];
    globalThis.fetch = async (url, init) => {
      requests.push({ url: String(url), method: init?.method, body: init?.body });
      if (requests.length === 1) {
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
      const ok = await requestSessionReview("sess-1", { consent: true });
      assert.equal(ok.used_remote_ai, true);
      assert.equal(requests[0].url, "/api/interview/live/sessions/sess-1/review");
      assert.equal(requests[0].method, "POST");
      assert.deepEqual(JSON.parse(String(requests[0].body)), { consent: true });

      await assert.rejects(
        () => requestSessionReview("sess-1", { consent: true }),
        (err) =>
          err instanceof InterviewLiveApiError &&
          err.status === 500 &&
          err.code === "internal_error" &&
          err.message.includes("nothing was saved"),
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});
