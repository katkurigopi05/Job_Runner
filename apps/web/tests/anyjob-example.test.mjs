import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { initialExample, stepExample } from "../src/lib/anyjob-example.ts";

describe("example practice", () => {
  test("shows one turn at a time and finishes only after the final turn", () => {
    const first = Object.freeze(initialExample());
    const last = stepExample(first, "next", 2);
    assert.deepEqual(first, { turnIndex: 0, finished: false });
    assert.deepEqual(last, { turnIndex: 1, finished: false });

    const report = stepExample(last, "next", 2);
    assert.deepEqual(report, { turnIndex: 1, finished: true });
    assert.deepEqual(stepExample(report, "next", 2), report);
  });

  test("goes back from the report to the last turn and stops at the first", () => {
    const first = initialExample();
    const last = stepExample(first, "next", 2);
    const report = stepExample(last, "next", 2);

    assert.deepEqual(stepExample(report, "back", 2), last);
    assert.deepEqual(stepExample(last, "back", 2), first);
    assert.deepEqual(stepExample(first, "back", 2), first);
  });

  test("restarts a finished example at the first turn", () => {
    const first = initialExample();
    const report = stepExample(first, "next", 1);

    assert.equal(report.finished, true);
    assert.deepEqual(stepExample(report, "restart", 1), first);
  });

  test("does not advance an empty example", () => {
    const first = initialExample();
    assert.deepEqual(stepExample(first, "next", 0), first);
  });
});
