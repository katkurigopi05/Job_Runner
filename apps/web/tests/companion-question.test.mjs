import assert from "node:assert/strict";
import test from "node:test";

import { detectQuestion, initialQuestionState } from "../src/lib/companion-question.ts";

const speech = (atMs) => ({ type: "speech", atMs });
const silence = (atMs) => ({ type: "silence", atMs });
const noise = (atMs) => ({ type: "noise", atMs });
const partial = (atMs, text) => ({ type: "partial", atMs, text });
const question = "How did you test the rollout?";
const cases = [
  ["repeated partials emit once", [
    speech(0), partial(100, question), silence(300), partial(800, question.toUpperCase()),
    partial(950, question), partial(1200, question), silence(1300),
  ], [[950, question]]],
  ["a revision restarts text stability", [
    speech(0), partial(50, "How did you test"), silence(200), partial(825, question),
    silence(850), silence(1075),
  ], [[1075, question]]],
  ["an interruption discards an unfinished question", [
    speech(0), partial(100, question), silence(200), { type: "interruption", atMs: 400 },
    partial(650, question), silence(1200),
  ], []],
  ["speaker resumes before the quiet interval closes", [
    speech(0), partial(100, question), silence(200), speech(700), silence(900),
    silence(1300), silence(1550),
  ], [[1550, question]]],
  ["noise breaks quiet without opening a speech turn", [
    noise(0), partial(50, question), silence(100), silence(800), speech(900),
    partial(950, question), silence(1000), noise(1500), silence(1550), silence(2200),
  ], [[2200, question]]],
  ["silence and a statement produce no question", [
    silence(0), silence(900), speech(1000), partial(1100, "The rollout has shipped."),
    silence(1300), silence(2000),
  ], []],
  ["a new turn may deliberately repeat a question", [
    speech(0), partial(50, question), silence(100), silence(750),
    speech(900), partial(950, question), silence(1000), silence(1650),
  ], [[750, question], [1650, question]]],
  ["unpunctuated prompts work and stale events are ignored", [
    speech(100), partial(300, "Walk me through your design"), partial(200, question),
    silence(350), silence(1000),
  ], [[1000, "Walk me through your design"]]],
];

for (const [name, events, expected] of cases) {
  test(name, () => {
    let state = initialQuestionState;
    const emitted = [];
    for (const event of events) {
      const result = detectQuestion(state, event);
      state = result.state;
      if (result.question) emitted.push([event.atMs, result.question]);
    }
    assert.deepEqual(emitted, expected);
  });
}
