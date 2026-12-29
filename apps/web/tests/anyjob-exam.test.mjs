import assert from "node:assert/strict";
import test from "node:test";
import { clockText, examApi, secondsRemaining, verdict } from "../src/lib/anyjob-exam.ts";

test("the clock counts down from each server reading and stops at zero", () => {
  assert.equal(secondsRemaining(61.1, 1000, 1000), 62);
  assert.equal(secondsRemaining(61.1, 1000, 2200), 60);
  assert.equal(secondsRemaining(63, 2200, 2200), 63);
  assert.equal(secondsRemaining(0.1, 1000, 2200), 0);
  assert.equal(clockText(60), "1:00");
  assert.equal(clockText(0), "0:00");
});

test("a result without a pass decision is distinct from a failing result", () => {
  assert.equal(verdict(null), "No pass decision");
  assert.equal(verdict(false), "Did not pass");
  assert.equal(verdict(true), "Passed");
});

test("pause sends the fault as JSON and resume uses the same session", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ id: "a/b" }));
  const { signal } = new AbortController();
  await examApi.pause("a/b", "listener", signal);
  await examApi.resume("a/b", signal);
  assert.deepEqual(fetch.mock.calls.map(({ arguments: [url, init] }) => [url, init.method, init.body]), [
    ["/api/interview/any-job/sessions/a%2Fb/exam/pause", "POST", '{"kind":"listener"}'],
    ["/api/interview/any-job/sessions/a%2Fb/exam/resume", "POST", undefined],
  ]);
});

test("a rejected sealed result is reported as damaged", async (t) => {
  t.mock.method(globalThis, "fetch", async () => Response.json({}, { status: 409 }));
  await assert.rejects(examApi.result("older", new AbortController().signal), /cannot be trusted/);
});
