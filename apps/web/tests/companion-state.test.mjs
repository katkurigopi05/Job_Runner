// The companion page's state: question numbers, stale replies, and what audio may fill in.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { companionReducer, initialCompanionState, shownState } from "../src/lib/companion-state.ts";

const question = (seq, text) => ({
  seq,
  text,
  origin: "typed",
  suggestion: { kind: "unknown", outline: [], star: [], protected: [], sources: [], beside: [], unknown: [], followups: [], ask_back: null },
});
const session = (changes = {}) => ({
  id: "s1", state: "active", saved: false, notes: "", questions: [],
  context: { application_id: "a1", company: "Acme", role: "Engineer", resume: "v3", items: [] },
  created_at: "2026-12-24T12:00:00Z", stopped_at: null, ...changes,
});
const run = (actions, start = initialCompanionState()) => actions.reduce(companionReducer, start);
const opened = (changes) => ({ type: "opened", session: session(changes) });

describe("the state the owner is shown", () => {
  test("is 'not started' until a session exists", () => {
    assert.equal(shownState(initialCompanionState()), "not_started");
  });

  test("is 'listening off' for a typed session, and follows pause and stop", () => {
    assert.equal(shownState(run([opened()])), "listening_off");
    assert.equal(shownState(run([opened({ state: "paused" })])), "paused");
    assert.equal(shownState(run([opened({ state: "stopped" })])), "stopped");
  });

  test("is 'listening' only while a source says it is", () => {
    const on = run([opened(), { type: "source", state: "listening", detail: "Meet tab" }]);
    assert.equal(shownState(on), "listening");
    assert.equal(shownState(run([{ type: "source", state: "lost", detail: "The tab closed." }], on)), "listening_off");
  });

  test("never says 'listening' for a paused session, whatever the source last said", () => {
    const paused = run([opened(), { type: "source", state: "listening", detail: "" }, opened({ state: "paused" })]);
    assert.equal(shownState(paused), "paused");
  });
});

describe("question numbers", () => {
  test("go up from the newest question a refresh brings back", () => {
    const state = run([opened({ questions: [question(4, "Old")] }), { type: "typed", text: "New" }, { type: "asked" }]);
    assert.equal(state.pending, 5);
  });

  test("go up even when the last question got no answer", () => {
    const state = run([opened(), { type: "typed", text: "A" }, { type: "asked" }, { type: "typed", text: "B" }, { type: "asked" }]);
    assert.equal(state.pending, 2);
  });

  test("a correction keeps the number it corrects", () => {
    const state = run([opened({ questions: [question(1, "How do you use Coffee?")] }), { type: "correct" }]);
    assert.equal(state.draft.text, "How do you use Coffee?");
    assert.equal(run([{ type: "asked" }], state).pending, 1);
  });

  test("cancelling a correction empties the box and goes back to new questions", () => {
    const state = run([opened({ questions: [question(1, "A")] }), { type: "correct" }, { type: "cancelCorrection" }, { type: "typed", text: "B" }, { type: "asked" }]);
    assert.equal(state.pending, 2);
  });
});

describe("answers", () => {
  const asking = run([opened(), { type: "typed", text: "First" }, { type: "asked" }]);

  test("the answer to the pending question is kept, and the box is emptied", () => {
    const state = run([{ type: "answered", question: question(1, "First") }], asking);
    assert.deepEqual(state.session.questions.map((q) => q.text), ["First"]);
    assert.equal(state.draft.text, "");
    assert.equal(state.pending, null);
  });

  test("an older answer that arrives after a newer question is dropped", () => {
    const newer = run([{ type: "typed", text: "Second" }, { type: "asked" }], asking);
    const state = run([{ type: "answered", question: question(1, "First") }], newer);
    assert.deepEqual(state.session.questions, []);
    assert.equal(state.pending, 2);
  });

  test("a failure of an older question does not end the newer one", () => {
    const newer = run([{ type: "typed", text: "Second" }, { type: "asked" }], asking);
    assert.equal(run([{ type: "failed", seq: 1, message: "down" }], newer).error, null);
    assert.equal(run([{ type: "failed", seq: 2, message: "down" }], newer).error, "down");
  });

  test("text typed while the answer was coming stays in the box", () => {
    const state = run([{ type: "typed", text: "Next one" }, { type: "answered", question: question(1, "First") }], asking);
    assert.equal(state.draft.text, "Next one");
  });

  test("a correction started while a newer question is pending survives its answer", () => {
    const state = run([
      opened({ questions: [question(1, "Coffee?")] }), { type: "typed", text: "Next?" }, { type: "asked" },
      { type: "correct" }, { type: "answered", question: question(2, "Next?") },
    ]);
    assert.deepEqual(state.session.questions.map((q) => q.text), ["Coffee?", "Next?"]);
    assert.deepEqual([state.correcting, state.draft.text, state.pending], [1, "Coffee?", null]);
    assert.equal(run([{ type: "typed", text: "Kafka?" }, { type: "asked" }], state).pending, 3);
  });

  test("a correction with the same words as the newer question survives its answer", () => {
    const state = run([
      opened({ questions: [question(1, "Why?")] }), { type: "typed", text: "Why?" }, { type: "asked" },
      { type: "correct" }, { type: "answered", question: question(2, "Why?") },
    ]);
    assert.deepEqual([state.correcting, state.draft.text], [1, "Why?"]);
  });

  test("a correction changed again while its answer was coming is still that correction", () => {
    const state = run([
      opened({ questions: [question(1, "Coffee?")] }), { type: "correct" }, { type: "typed", text: "Kafka?" }, { type: "asked" },
      { type: "typed", text: "Kafka Streams?" }, { type: "answered", question: question(1, "Kafka?") },
    ]);
    assert.deepEqual([state.correcting, state.draft.text], [1, "Kafka Streams?"]);
  });

  test("an answered correction is over", () => {
    const state = run([
      opened({ questions: [question(1, "Coffee?")] }), { type: "correct" }, { type: "typed", text: "Kafka?" },
      { type: "asked" }, { type: "answered", question: question(1, "Kafka?") },
    ]);
    assert.deepEqual([state.correcting, state.draft.text], [null, ""]);
  });

  test("a correction overtaken by a newer question is asked as a new one", () => {
    const state = run([
      opened({ questions: [question(1, "Coffee?")] }), { type: "typed", text: "Next?" }, { type: "asked" },
      { type: "correct" }, { type: "answered", question: question(2, "Next?") },
      { type: "typed", text: "Kafka?" }, { type: "asked" }, { type: "answered", question: question(3, "Kafka?") },
    ]);
    assert.deepEqual(state.session.questions.map((asked) => asked.text), ["Coffee?", "Next?", "Kafka?"]);
    assert.deepEqual([state.correcting, state.pending, state.draft.text], [null, null, ""]);
  });

  test("a corrected question replaces its first wording", () => {
    const state = run([
      opened({ questions: [question(1, "Coffee?")] }), { type: "correct" },
      { type: "typed", text: "Kafka?" }, { type: "asked" }, { type: "answered", question: question(1, "Kafka?") },
    ]);
    assert.deepEqual(state.session.questions.map((q) => q.text), ["Kafka?"]);
  });
});

describe("what a heard question may do", () => {
  test("fills an empty box and asks nothing", () => {
    const state = run([opened(), { type: "heard", text: "Tell me about Kafka" }]);
    assert.deepEqual(state.draft, { text: "Tell me about Kafka", origin: "audio" });
    assert.equal(state.pending, null);
  });

  test("never overwrites what the owner typed: it waits beside the box", () => {
    const state = run([opened(), { type: "typed", text: "My own" }, { type: "heard", text: "Heard one" }]);
    assert.equal(state.draft.text, "My own");
    assert.equal(state.heard, "Heard one");
    const used = run([{ type: "useHeard" }], state);
    assert.deepEqual([used.draft.text, used.draft.origin, used.heard], ["Heard one", "audio", null]);
  });

  test("is ignored unless the session is active", () => {
    const state = run([opened({ state: "paused" }), { type: "heard", text: "Heard" }]);
    assert.equal(state.draft.text, "");
    assert.equal(state.heard, null);
  });
});

describe("automatic hints", () => {
  const auto = [opened(), { type: "autoHints", on: true }];
  const heard = (text) => ({ type: "heard", text });

  test("are off until the owner turns them on, and turning them on asks nothing", () => {
    assert.equal(run([opened(), heard("How do you use Kafka?")]).due, false);
    assert.equal(run([opened(), heard("How do you use Kafka?"), { type: "autoHints", on: true }]).due, false);
  });

  test("ask for a heard question once, and never for a typed one", () => {
    assert.equal(run([...auto, { type: "typed", text: "Mine" }]).due, false);
    const state = run([...auto, heard("How do you use Kafka?")]);
    assert.equal(state.due, true);
    assert.equal(run([{ type: "asked" }], state).due, false);
  });

  test("a newer heard question replaces one still being answered", () => {
    const state = run([...auto, heard("First?"), { type: "asked" }, heard("Second?"), { type: "asked" }]);
    assert.deepEqual([state.draft.text, state.pending], ["Second?", 2]);
    const late = run([{ type: "answered", question: question(1, "First?") }], state);
    assert.deepEqual(late.session.questions, []);
  });

  test("go on after a failure, but not over text the owner changed", () => {
    const failed = run([...auto, heard("First?"), { type: "asked" }, { type: "failed", seq: 1, message: "down" }]);
    assert.deepEqual([run([heard("Second?")], failed).draft.text, run([heard("Second?")], failed).due], ["Second?", true]);
    const edited = run([{ type: "typed", text: "First, in Go?" }, heard("Second?")], failed);
    assert.deepEqual([edited.draft.text, edited.heard, edited.due], ["First, in Go?", "Second?", false]);
  });

  test("wait while the owner is typing or correcting", () => {
    const typing = run([...auto, { type: "typed", text: "Mine" }, heard("Heard?")]);
    assert.deepEqual([typing.draft.text, typing.heard, typing.due], ["Mine", "Heard?", false]);
    const correcting = run([...auto, opened({ questions: [question(1, "Coffee?")] }), { type: "correct" }, heard("Heard?")]);
    assert.deepEqual([correcting.correcting, correcting.heard, correcting.due], [1, "Heard?", false]);
    const cleared = run([opened({ questions: [question(1, "Coffee?")] }), { type: "correct" }, { type: "typed", text: "" }, heard("Heard?")]);
    assert.deepEqual([cleared.correcting, cleared.draft.text, cleared.heard], [1, "", "Heard?"]);
  });

  test("do not carry over to another session", () => {
    assert.equal(run([...auto, opened({ id: "s2" })]).autoHints, false);
  });
});

test("words still being said go in the box only when the owner puts them there", () => {
  const state = run([opened(), { type: "autoHints", on: true }, { type: "useWords", text: "about your last job" }]);
  assert.deepEqual([state.draft, state.due], [{ text: "about your last job", origin: "audio" }, false]);
  const next = run([{ type: "heard", text: "Heard?" }], state);
  assert.deepEqual([next.draft.text, next.heard, next.due], ["about your last job", "Heard?", false]);
});

test("closing a session leaves none of its text behind", () => {
  const state = run([opened({ notes: "private", questions: [question(1, "Secret")] }), { type: "typed", text: "Draft" }, { type: "closed" }]);
  assert.deepEqual(state, initialCompanionState());
});
