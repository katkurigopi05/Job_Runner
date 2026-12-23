// Unit tests for the coding page helpers: drafts, run checks, result wording, fetch errors.
import assert from "node:assert/strict";
import { afterEach, describe, test } from "node:test";

import {
  CodingApiError,
  MAX_CODE_BYTES,
  codeFor,
  fetchAttempts,
  outcomeOf,
  runBlocker,
  runCode,
  selectedRunner,
  withDraft,
} from "../src/lib/interview-coding.ts";

const problem = {
  id: "running-total", title: "Running total", difficulty: "easy", topics: ["arrays"],
  statement: "Add as you go.", entrypoint: "running_total",
  signatures: { python: "def running_total(values):\n    pass\n", javascript: "function running_total(values) {}\n" },
  visible_tests: [],
};
const docker = { name: "docker", available: false, reason: "Docker is not running", default: true };
const local = { name: "local", available: true, reason: "", default: false };
const result = (overrides = {}) => ({
  stdout: "", stderr: "", exit_code: 0, timed_out: false, truncated: false,
  runner: "docker", duration_ms: 12, tests: null, ...overrides,
});
const check = (name, passed) => ({ name, passed });

describe("drafts", () => {
  test("starts from the signature and keeps one draft per problem and language", () => {
    const empty = {};
    const python = withDraft(empty, problem.id, "python", "print(1)");
    const both = withDraft(python, problem.id, "javascript", "console.log(1)");

    assert.deepEqual(empty, {});
    assert.equal(codeFor(python, problem, "javascript"), problem.signatures.javascript);
    assert.equal(codeFor(both, problem, "python"), "print(1)");
    assert.equal(codeFor(both, { ...problem, id: "other" }, "python"), problem.signatures.python);
  });

  test("keeps a draft the owner emptied instead of restoring the signature", () => {
    assert.equal(codeFor(withDraft({}, problem.id, "python", ""), problem, "python"), "");
  });
});

describe("runner choice", () => {
  test("stays on the default runner when it is unavailable", () => {
    assert.equal(selectedRunner([docker, local], null), docker);
  });

  test("uses the chosen runner, whatever the default is now", () => {
    assert.equal(selectedRunner([docker, local], "local"), local);
    const movedDefault = [{ ...docker, default: false }, { ...local, default: true }];
    assert.equal(selectedRunner(movedDefault, "docker"), movedDefault[0]);
  });
});

describe("runBlocker", () => {
  test("allows a run with code and an available runner", () => {
    assert.equal(runBlocker("x", local), null);
  });

  test("names the reason when the runner is unavailable", () => {
    assert.match(runBlocker("x", docker), /Docker is not running/);
  });

  test("blocks empty code and an unknown runner", () => {
    assert.ok(runBlocker("  \n", local));
    assert.ok(runBlocker("x", undefined));
  });

  test("measures the code limit in bytes, not characters", () => {
    assert.equal(runBlocker("a".repeat(MAX_CODE_BYTES), local), null);
    assert.match(runBlocker("é".repeat(MAX_CODE_BYTES / 2 + 1), local), /64 KiB/);
  });
});

describe("outcomeOf", () => {
  test("counts tests and passes only when all of them did", () => {
    assert.deepEqual(outcomeOf(result({ tests: [check("a", true), check("b", false)] })),
      { ok: false, text: "1 of 2 tests passed" });
    assert.deepEqual(outcomeOf(result({ tests: [check("a", true)] })),
      { ok: true, text: "1 of 1 test passed" });
  });

  test("reports a timeout before anything else", () => {
    const outcome = outcomeOf(result({ timed_out: true, exit_code: null, tests: [] }));
    assert.equal(outcome.ok, false);
    assert.match(outcome.text, /10 seconds/);
  });

  test("reports a crash that produced no test results", () => {
    assert.deepEqual(outcomeOf(result({ exit_code: 1 })), { ok: false, text: "Exited with code 1" });
    assert.equal(outcomeOf(result({ exit_code: 1, tests: [] })).text, "Exited with code 1");
    assert.equal(outcomeOf(result({ exit_code: null })).ok, false);
  });

  test("does not call a crash a pass when every reported test passed", () => {
    assert.equal(outcomeOf(result({ exit_code: 1, tests: [check("a", true)] })).ok, false);
  });
});

describe("fetchers", () => {
  const realFetch = globalThis.fetch;
  afterEach(() => { globalThis.fetch = realFetch; });

  test("keeps the envelope code and message of a failed run", async () => {
    globalThis.fetch = async () => Response.json(
      { error: { code: "runner_unavailable", message: "Docker is not running" } }, { status: 503 });
    await assert.rejects(
      runCode({ language: "python", code: "x", problem_id: problem.id, mode: "run", runner: "docker" }),
      (error) => error instanceof CodingApiError && error.code === "runner_unavailable" &&
        error.status === 503 && error.message === "Docker is not running",
    );
  });

  test("falls back to the status when the body is not the envelope", async () => {
    globalThis.fetch = async () => new Response("Internal Server Error", { status: 500 });
    await assert.rejects(fetchAttempts(problem.id), /Request failed \(500\)/);
  });

  test("asks for one problem's attempts", async () => {
    let asked = "";
    globalThis.fetch = async (url) => { asked = url; return Response.json([]); };
    assert.deepEqual(await fetchAttempts(problem.id), []);
    assert.equal(asked, "/api/interview/coding/attempts?problem_id=running-total");
  });
});
