// Deterministic mock of the coding page API. Nothing is executed: the hidden
// test passes only when the code contains "handles_empty".
//   GET  /interview/coding/problems, /problems/{id}, /runners, /attempts
//   POST /interview/coding/run
//   POST /__coding-mode  { dockerReason?, stopDockerOnRun?, defaultRunner? }

const problems = [
  {
    id: "running-total", title: "Running total", difficulty: "easy", topics: ["arrays"],
    statement: "Return a list where each item is the sum of the values so far.",
    entrypoint: "running_total",
    signatures: {
      python: "def running_total(values):\n    pass\n",
      javascript: "function running_total(values) {\n}\n",
    },
    visible_tests: [{ name: "three values", args: [[1, 2, 3]], expected: [1, 3, 6] }],
  },
  {
    id: "bracket-depth", title: "Bracket depth", difficulty: "medium", topics: ["stacks", "strings"],
    statement: "Return how deeply the brackets are nested.",
    entrypoint: "bracket_depth",
    signatures: {
      python: "def bracket_depth(text):\n    pass\n",
      javascript: "function bracket_depth(text) {\n}\n",
    },
    visible_tests: [{ name: "nested pair", args: ["(())"], expected: 2 }],
  },
];

const MAX_ATTEMPTS = 50;

export function createCodingHandler(now) {
  let attempts = [];
  let dockerReason = "";
  let stopDockerOnRun = false;
  let defaultRunner = "docker";

  function run(body, json) {
    if (body.runner === "docker" && stopDockerOnRun) dockerReason = "Docker is not running";
    if (body.runner === "docker" && dockerReason) {
      return json({ error: { code: "runner_unavailable", message: dockerReason } }, 503);
    }
    const problem = problems.find((item) => item.id === body.problem_id);
    const visible = problem.visible_tests.map(({ name }) => ({ name, passed: true }));
    const hidden = { name: "Hidden test 1", passed: body.code.includes("handles_empty") };
    // Like the API, only a run's results carry a message.
    const tests = body.mode === "submit"
      ? [...visible, hidden]
      : visible.map((test) => ({ ...test, message: "" }));
    attempts = [{
      id: `00000000-0000-4000-8600-${String(attempts.length + 1).padStart(12, "0")}`,
      problem_id: problem.id, language: body.language, mode: body.mode, runner: body.runner,
      passed: tests.filter((test) => test.passed).length, total: tests.length, created_at: now,
    }, ...attempts];
    return json({
      // Like the API, a submit returns no output: it could reveal the hidden inputs.
      stdout: body.mode === "submit" ? "" : `ran ${body.language}\n`, stderr: "", exit_code: 0, timed_out: false, truncated: false,
      runner: body.runner, duration_ms: 42, tests,
    });
  }

  return {
    reset() {
      attempts = [];
      dockerReason = "";
      stopDockerOnRun = false;
      defaultRunner = "docker";
    },
    setMode(mode) {
      dockerReason = mode.dockerReason ?? "";
      stopDockerOnRun = mode.stopDockerOnRun ?? false;
      defaultRunner = mode.defaultRunner ?? "docker";
      return { ok: true };
    },
    handle(req, url, body, json) {
      const prefix = "/interview/coding";
      if (!url.pathname.startsWith(`${prefix}/`)) return false;
      const key = `${req.method} ${url.pathname.slice(prefix.length)}`;
      const problem = problems.find((item) => key === `GET /problems/${item.id}`);
      if (problem) json(problem);
      else if (key === "GET /problems") json(problems);
      else if (key === "GET /runners") {
        json({ runners: [
          { name: "docker", available: !dockerReason, reason: dockerReason, default: defaultRunner === "docker" },
          { name: "local", available: true, reason: "", default: defaultRunner === "local" },
        ] });
      } else if (key === "GET /attempts") {
        const problemId = url.searchParams.get("problem_id");
        json(attempts.filter((item) => problemId === null || item.problem_id === problemId).slice(0, MAX_ATTEMPTS));
      } else if (key === "POST /run") run(body, json);
      else return false;
      return true;
    },
  };
}
