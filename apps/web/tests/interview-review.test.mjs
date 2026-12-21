// Unit tests for the AI review helpers: feedback order, blockers, request shape, errors.
import assert from "node:assert/strict";
import { afterEach, describe, test } from "node:test";

import {
  ReviewApiError,
  codeReviewBlocker,
  designReviewBlocker,
  feedbackSections,
  fetchReviewDisclosure,
  requestReview,
} from "../src/lib/interview-review.ts";

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
});

function stubFetch(status, body) {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  };
  return calls;
}

describe("feedbackSections", () => {
  test("keeps the fixed order and drops empty sections and non-text points", () => {
    const sections = feedbackSections("coding", {
      edge_cases_missed: ["Empty list."],
      correctness: ["Correct.", "", 7],
      readability: [],
      unknown: ["ignored"],
    });
    assert.deepEqual(sections, [
      { label: "Correctness", points: ["Correct."] },
      { label: "Edge cases missed", points: ["Empty list."] },
    ]);
  });

  test("reads the design sections", () => {
    const sections = feedbackSections("design", { trade_offs: ["Cost."], data_flow: "not a list" });
    assert.deepEqual(sections, [{ label: "Trade-offs", points: ["Cost."] }]);
  });
});

describe("blockers", () => {
  test("code must be non-blank and within the byte limit", () => {
    assert.equal(codeReviewBlocker("   \n", 10), "Write some code to review.");
    assert.equal(codeReviewBlocker("é".repeat(6), 10), "The code is over the 64 KiB limit.");
    assert.equal(codeReviewBlocker("x = 1", 10), null);
  });

  test("a board needs a prompt and must fit", () => {
    assert.equal(designReviewBlocker(null, true), "Pick a prompt to review the board against.");
    assert.equal(designReviewBlocker("design-cache", false), "The board is over the 2 MiB limit.");
    assert.equal(designReviewBlocker("design-cache", true), null);
  });
});

describe("fetchers", () => {
  test("requestReview posts the body with the chosen provider and the acknowledgement", async () => {
    const calls = stubFetch(200, { provider: "local", feedback: {} });
    await requestReview("coding", { problem_id: "p-1", language: "python", code: "x" }, "local");
    assert.equal(calls[0].url, "/api/interview/coding/review");
    assert.equal(calls[0].init.method, "POST");
    assert.deepEqual(JSON.parse(calls[0].init.body), {
      problem_id: "p-1", language: "python", code: "x", provider: "local", acknowledged: true,
    });
  });

  test("fetchReviewDisclosure reads the kind's disclosure", async () => {
    const calls = stubFetch(200, { kaggle: {}, local: {} });
    await fetchReviewDisclosure("design");
    assert.equal(calls[0].url, "/api/interview/design/review/disclosure");
  });

  test("an error envelope becomes a ReviewApiError with its message", async () => {
    stubFetch(409, { error: { code: "invalid_state", message: "The kaggle model could not review this." } });
    await assert.rejects(
      requestReview("design", { prompt_id: "d", scene: {}, notes: "" }, "kaggle"),
      (error) => error instanceof ReviewApiError && error.status === 409
        && error.message === "The kaggle model could not review this.",
    );
  });
});
