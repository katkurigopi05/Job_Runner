// Unit tests for Wave 2 live interview insights helpers (throttle + practice cap).
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  COACHING_STRIP_INTERVAL_MS,
  MAX_PRACTICE_QUESTIONS,
  buildQuestionsQuery,
  createPracticeSession,
  initialThrottledLiveState,
  nextThrottledLiveDelivery,
  practiceErrorMessage,
  togglePracticeKey,
} from "../src/lib/interview-live-insights.ts";

function sampleLive(overrides = {}) {
  return {
    words: 24,
    words_per_minute: 145,
    pace: "good",
    filler_count: 1,
    fillers_per_100_words: 4.2,
    hint: "Steady pace.",
    ...overrides,
  };
}

describe("nextThrottledLiveDelivery", () => {
  test("shows first non-null reading immediately and throttles subsequent updates to once per second", () => {
    const first = sampleLive({ words_per_minute: 140, hint: "First" });
    const second = sampleLive({ words_per_minute: 165, pace: "fast", hint: "Second" });
    const third = sampleLive({ words_per_minute: 170, pace: "fast", hint: "Third" });

    let state = initialThrottledLiveState();
    assert.equal(state.displayed, null);

    // t = 1000: first reading displays immediately
    state = nextThrottledLiveDelivery(state, first, 1000, true, COACHING_STRIP_INTERVAL_MS);
    assert.deepEqual(state.displayed, first);
    assert.equal(state.pending, null);
    assert.equal(state.updatedAtMs, 1000);

    // t = 1300 (within 1000 ms window): display stays on `first`, latest buffered in `pending`
    state = nextThrottledLiveDelivery(state, second, 1300, true, COACHING_STRIP_INTERVAL_MS);
    assert.deepEqual(state.displayed, first);
    assert.deepEqual(state.pending, second);
    assert.equal(state.updatedAtMs, 1000);

    // t = 1999 (still inside window): pending replaced by `third`, display still `first`
    state = nextThrottledLiveDelivery(state, third, 1999, true, COACHING_STRIP_INTERVAL_MS);
    assert.deepEqual(state.displayed, first);
    assert.deepEqual(state.pending, third);

    // t = 2000 (1000 ms elapsed): updates to `third` and clears `pending`
    state = nextThrottledLiveDelivery(state, third, 2000, true, COACHING_STRIP_INTERVAL_MS);
    assert.deepEqual(state.displayed, third);
    assert.equal(state.pending, null);
    assert.equal(state.updatedAtMs, 2000);
  });

  test("clears on null without resetting the deadline for the next reading", () => {
    const first = sampleLive();
    const second = sampleLive({ words_per_minute: 160 });

    let state = nextThrottledLiveDelivery(initialThrottledLiveState(), first, 1000, true);
    state = nextThrottledLiveDelivery(state, second, 1200, true);
    assert.deepEqual(state.displayed, first);
    assert.deepEqual(state.pending, second);

    // Null clears immediately without waiting for the 1000 ms window
    state = nextThrottledLiveDelivery(state, null, 1250, true);
    assert.equal(state.displayed, null);
    assert.equal(state.pending, null);
    assert.equal(state.updatedAtMs, 1000);

    const resumed = sampleLive({ words_per_minute: 132 });
    state = nextThrottledLiveDelivery(state, resumed, 1300, true);
    assert.equal(state.displayed, null);
    assert.deepEqual(state.pending, resumed);
    state = nextThrottledLiveDelivery(state, resumed, 2000, true);
    assert.deepEqual(state.displayed, resumed);
    assert.equal(state.pending, null);
  });

  test("clears immediately and stays hidden when disabled", () => {
    const first = sampleLive();
    let state = nextThrottledLiveDelivery(initialThrottledLiveState(), first, 1000, true);
    assert.deepEqual(state.displayed, first);

    state = nextThrottledLiveDelivery(state, first, 1100, false);
    assert.equal(state.displayed, null);
    assert.equal(state.pending, null);

    // While disabled, incoming readings stay hidden
    const later = sampleLive({ words_per_minute: 155 });
    state = nextThrottledLiveDelivery(state, later, 5000, false);
    assert.equal(state.displayed, null);
  });
});

describe("togglePracticeKey", () => {
  test("caps selection at 10 questions and allows toggling off to add another", () => {
    let selected = [];
    for (let i = 1; i <= MAX_PRACTICE_QUESTIONS; i += 1) {
      selected = togglePracticeKey(selected, `q-${i}`);
    }
    assert.equal(selected.length, 10);

    // Adding an 11th key is ignored
    const afterEleventh = togglePracticeKey(selected, "q-11");
    assert.deepEqual(afterEleventh, selected);
    assert.equal(afterEleventh.length, 10);

    // Removing an existing key reduces length to 9 and lets q-11 in
    const afterRemove = togglePracticeKey(afterEleventh, "q-3");
    assert.equal(afterRemove.length, 9);
    assert.equal(afterRemove.includes("q-3"), false);

    const afterAdd = togglePracticeKey(afterRemove, "q-11");
    assert.equal(afterAdd.length, 10);
    assert.equal(afterAdd[9], "q-11");
  });

  test("ignores empty keys", () => {
    assert.deepEqual(togglePracticeKey(["q-1"], ""), ["q-1"]);
  });
});

describe("createPracticeSession", () => {
  test("rejects empty and >10 question selections without calling fetch", async () => {
    let called = false;
    const originalFetch = globalThis.fetch;
    globalThis.fetch = async () => {
      called = true;
      throw new Error("fetch should not be called");
    };
    try {
      await assert.rejects(
        () => createPracticeSession({ question_keys: [] }),
        (err) => err && err.code === "invalid_request" && err.status === 400,
      );
      const eleven = Array.from({ length: 11 }, (_, i) => `q-${i + 1}`);
      await assert.rejects(
        () => createPracticeSession({ question_keys: eleven }),
        (err) => err && err.code === "invalid_request" && err.status === 400,
      );
      assert.equal(called, false);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  test("preserves invalid-request feedback and gives a fixed message for network failures", async () => {
    const originalFetch = globalThis.fetch;
    const session = { question_keys: ["q-1"] };
    try {
      globalThis.fetch = async () => Response.json({
        error: { code: "invalid_request", message: "That question is unavailable." },
      }, { status: 400 });
      await assert.rejects(() => createPracticeSession(session), (error) => {
        assert.equal(practiceErrorMessage(error), "That question is unavailable.");
        return true;
      });

      globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
      await assert.rejects(() => createPracticeSession(session), (error) => {
        assert.equal(
          practiceErrorMessage(error),
          "Could not start practice. Check that Job Runner is running and try again.",
        );
        return true;
      });
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});

describe("buildQuestionsQuery", () => {
  test("omits blank filters and zero offset", () => {
    assert.equal(buildQuestionsQuery({}), "");
    assert.equal(
      buildQuestionsQuery({ type: "", topic: "  ", difficulty: "", q: "", offset: 0, limit: 20 }),
      "?limit=20",
    );
    assert.equal(
      buildQuestionsQuery({
        type: "behavioral",
        topic: "debugging",
        difficulty: "medium",
        q: "production bug",
        limit: 20,
        offset: 40,
      }),
      "?type=behavioral&topic=debugging&difficulty=medium&q=production+bug&limit=20&offset=40",
    );
  });
});
