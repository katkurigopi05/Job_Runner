import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { setImmediate } from "node:timers/promises";
import { test } from "node:test";

const hooks = registerHooks({
  resolve(specifier, context, nextResolve) {
    const isReportImport = specifier === "./anyjob-api" && context.parentURL?.endsWith("/anyjob-report.ts");
    return nextResolve(isReportImport ? `${specifier}.ts` : specifier, context);
  },
});
const { finish, report, reportView, retry, watchReport } = await import("../src/lib/anyjob-report.ts");
hooks.deregister();

function reply(state, fields = {}) {
  return { state, detail: "", score: null, passed: null, critical_missed: [], criteria: [], not_covered: [], ...fields };
}

test("ready reports show evidence and sort levels weakest first", () => {
  const levels = [4, 2, 0, 3, 1];
  const raw = reply("ready", {
    score: 72,
    critical_missed: ["Stock checks"],
    not_covered: ["Scheduling"],
    criteria: levels.map((level) => ({
      skill: `Skill ${level}`, level, quote: "I checked every label.", why: "You gave an example.",
      next_step: "Say what changed.",
    })),
  });
  const view = reportView(raw);
  assert.equal(view.state, "ready");
  assert.equal(view.score, "72 of 100. The pass mark is 70.");
  assert.equal(view.disclaimer, "A practice score from a model. It is not a prediction of a real interview.");
  assert.deepEqual(view.criticalMissed, ["Stock checks"]);
  assert.deepEqual(view.notCovered, ["Scheduling"]);
  assert.deepEqual(view.skills.map(({ level }) => level), ["not shown", "weak", "partly", "good", "strong"]);
  assert.deepEqual(view.skills[0], {
    skill: "Skill 0", level: "not shown", quote: "I checked every label.", why: "You gave an example.",
    next_step: "Say what changed.",
  });
  assert.deepEqual(raw.criteria.map(({ level }) => level), levels);
});

test("not enough evidence has a reason and no mark", () => {
  assert.deepEqual(reportView(reply("not_enough", { detail: "Too few answers.", not_covered: ["Scheduling"] })), {
    state: "not_enough", message: "Too few answers.", notCovered: ["Scheduling"],
  });
});

test("a lesson shows what was shown and never a score", () => {
  const lesson = { state: "taught", without_help: [], with_help: [{ skill: "Stock checks", note: "" }], not_yet: [], not_reached: ["Scheduling"], try_first: "Stock checks" };
  assert.deepEqual(reportView(lesson), {
    state: "taught",
    message: "Next time, try this first: Stock checks.",
    groups: [
      { title: "Shown with help", skills: [{ skill: "Stock checks", note: "" }] },
      { title: "Not reached in this lesson", skills: [{ skill: "Scheduling", note: "" }] },
    ],
    next: null,
  });
  assert.equal(reportView({ ...lesson, with_help: [], not_reached: [], try_first: "" }).message, "You showed every skill without help.");
  const next = { on: "2026-12-31", skill: "Stock checks", action: "Say it aloud." };
  assert.deepEqual(reportView({ ...lesson, next }).next, next);
});

test("judging and failure have plain status messages", () => {
  assert.deepEqual(reportView(reply("judging")), { state: "judging", message: "Reading your answers." });
  assert.deepEqual(reportView(reply("failed", { detail: "Could not read the answers." })), {
    state: "failed", message: "Could not read the answers.",
  });
});

function mockReports(t, states) {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push([url, options.method ?? "GET"]);
    return Response.json(reply(states.shift() ?? "judging"));
  });
  return calls;
}

test("finish polls after two seconds and stops when the report arrives", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const calls = mockReports(t, ["judging", "not_enough"]);
  const result = watchReport("s", finish, new AbortController().signal, () => {});
  await setImmediate();
  t.mock.timers.tick(1_999);
  assert.equal(calls.length, 1);
  t.mock.timers.tick(1);
  assert.equal((await result).state, "not_enough");
  t.mock.timers.tick(180_000);
  assert.deepEqual(calls, [
    ["/api/interview/any-job/sessions/s/finish", "POST"],
    ["/api/interview/any-job/sessions/s/report", "GET"],
  ]);
});

test("polling stops at three minutes", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const calls = mockReports(t, []);
  const result = watchReport("s", finish, new AbortController().signal, () => {});
  const rejected = assert.rejects(result, /longer than three minutes/);
  await setImmediate();
  for (let poll = 1; poll < 90; poll += 1) {
    t.mock.timers.tick(2_000);
    await setImmediate();
  }
  assert.equal(calls.length, 90);
  t.mock.timers.tick(2_000);
  await rejected;
  assert.equal(calls.length, 90);
});

test("closing cancels scheduled reads", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const calls = mockReports(t, []);
  const page = new AbortController();
  const result = watchReport("s", finish, page.signal, () => {});
  await setImmediate();
  page.abort();
  await assert.rejects(result, { name: "AbortError" });
  t.mock.timers.tick(180_000);
  assert.equal(calls.length, 1);
});

test("retry posts to the report route and starts a fresh poll", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const calls = mockReports(t, ["failed", "judging", "not_enough"]);
  const { signal } = new AbortController();
  assert.equal((await report("s", signal)).state, "failed");
  const result = watchReport("s", retry, signal, () => {});
  await setImmediate();
  t.mock.timers.tick(2_000);
  assert.equal((await result).state, "not_enough");
  assert.deepEqual(calls.map(([, method]) => method), ["GET", "POST", "GET"]);
  assert.ok(calls.every(([url]) => url.endsWith("/sessions/s/report")));
});
