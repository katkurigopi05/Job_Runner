import { test as base, expect, type APIRequestContext, type Page } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const RUN_REFUSED = /the server responded with a status of 503/;

const test = base.extend<{ runtimeErrors: string[] }>({
  runtimeErrors: [
    async ({ page }, use) => {
      const errors: string[] = [];
      page.on("pageerror", (error) => errors.push(error.message));
      page.on("console", (message) => {
        if (message.type() === "error") errors.push(message.text());
      });
      await use(errors);
      expect(errors, "browser runtime/console errors").toEqual([]);
    },
    { auto: true },
  ],
});

async function callsTo(request: APIRequestContext, path: string) {
  const calls = (await (await request.get(`${apiOrigin}/__calls`)).json()) as {
    path: string;
    query: string;
    body: Record<string, unknown>;
  }[];
  return calls.filter((call) => call.path === `/interview/coding${path}`);
}

async function runRequests(request: APIRequestContext) {
  return (await callsTo(request, "/run")).map((call) => call.body);
}

async function setMode(request: APIRequestContext, mode: Record<string, unknown>) {
  expect((await request.post(`${apiOrigin}/__coding-mode`, { data: mode })).ok()).toBeTruthy();
}

const editor = (page: Page, language: string) =>
  page.getByRole("textbox", { name: `${language} code`, exact: true });
const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });
const result = (page: Page) => page.getByRole("region", { name: "Result", exact: true });
const attempts = (page: Page) => page.getByRole("list", { name: "Past attempts" }).getByRole("listitem");

test.beforeEach(async ({ page, request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
  await page.goto("/interview/live");
});

async function openCoding(page: Page) {
  const nav = page.getByRole("navigation", { name: "Main" });
  await nav.getByRole("link", { name: "Coding", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/coding$/);
  await expect(nav.getByRole("link", { name: "Coding", exact: true })).toHaveAttribute("aria-current", "page");
  await expect(editor(page, "Python")).toBeVisible();
}

test("run sends the typed code and shows its output, tests and attempt", async ({ page, request }) => {
  await openCoding(page);
  await expect(page.getByRole("heading", { name: "Running total" })).toBeVisible();
  await expect(page.getByText("running_total([1,2,3]) → [1,3,6]")).toBeVisible();
  await expect(page.getByText("No attempts at this problem yet.")).toBeVisible();

  await editor(page, "Python").fill("print('typed')");
  await button(page, "Run").click();

  await expect(result(page).getByRole("status")).toContainText("1 of 1 test passed");
  await expect(result(page).getByText("ran python")).toBeVisible();
  await expect(result(page).getByText("Hidden test")).toHaveCount(0);
  await expect(attempts(page)).toHaveCount(1);
  await expect(attempts(page)).toContainText("Run: 1 of 1 passed");
  expect(await runRequests(request)).toEqual([{
    language: "python", code: "print('typed')", problem_id: "running-total", mode: "run", runner: "docker",
  }]);
});

test("submit shows a failing hidden test, then passes once it is fixed", async ({ page, request }) => {
  await openCoding(page);
  await button(page, "Submit").click();

  await expect(result(page).getByRole("status")).toContainText("1 of 2 tests passed");
  const failing = result(page).getByRole("listitem").filter({ hasText: "Failed" });
  await expect(failing).toHaveCount(1);
  await expect(failing).toContainText("Hidden test 1");
  await expect(result(page).getByText("Submit does not show output. Use Run to see it.")).toBeVisible();

  await editor(page, "Python").fill("handles_empty = True");
  await button(page, "Submit").click();
  await expect(result(page).getByRole("status")).toContainText("2 of 2 tests passed");
  await expect(attempts(page)).toHaveText([/Submit: 2 of 2 passed/, /Submit: 1 of 2 passed/]);
  expect((await runRequests(request)).map((body) => body.mode)).toEqual(["submit", "submit"]);
});

test("an unavailable default runner blocks the run until the owner chooses another", async ({ page, request }) => {
  await setMode(request, { dockerReason: "The Python image is missing" });
  await openCoding(page);

  const docker = page.getByRole("radio", { name: /^Docker/ });
  const local = page.getByRole("radio", { name: /^Local/ });
  await expect(docker).toBeDisabled();
  await expect(docker).toBeChecked();
  await expect(page.getByText("Unavailable: The Python image is missing", { exact: true })).toBeVisible();
  await expect(page.getByText("Runs as you, on this Mac")).toBeVisible();
  await expect(button(page, "Run")).toBeDisabled();
  await expect(button(page, "Submit")).toBeDisabled();

  await local.check();
  await button(page, "Run").click();
  await expect(result(page).getByRole("status")).toContainText("Local");
  expect((await runRequests(request)).map((body) => body.runner)).toEqual(["local"]);

  await setMode(request, {});
  await button(page, "Check again").click();
  await expect(docker).toBeEnabled();
  await expect(local).toBeChecked();
});

test("a new server default does not change the selected runner", async ({ page, request }) => {
  await setMode(request, { dockerReason: "Docker is not running" });
  await openCoding(page);
  const docker = page.getByRole("radio", { name: /^Docker/ });
  await expect(docker).toBeChecked();

  await setMode(request, { defaultRunner: "local" });
  await button(page, "Check again").click();

  await expect(page.getByRole("radio", { name: /^Local \(default\)/ })).not.toBeChecked();
  await expect(docker).toBeEnabled();
  await expect(docker).toBeChecked();
  await button(page, "Run").click();
  await expect(result(page).getByRole("status")).toContainText("Docker");
  expect((await runRequests(request)).map((body) => body.runner)).toEqual(["docker"]);
});

test("attempts are listed for the open problem only", async ({ page, request }) => {
  await openCoding(page);
  await button(page, "Run").click();
  await expect(attempts(page)).toHaveText([/Run: 1 of 1 passed/]);

  const problem = page.getByLabel("Problem", { exact: true });
  await problem.selectOption("bracket-depth");
  await expect(page.getByText("No attempts at this problem yet.")).toBeVisible();
  await button(page, "Submit").click();
  await expect(attempts(page)).toHaveText([/Submit: 1 of 2 passed/]);

  await problem.selectOption("running-total");
  await expect(attempts(page)).toHaveText([/Run: 1 of 1 passed/]);
  const queries = (await callsTo(request, "/attempts")).map((call) => call.query);
  expect(new Set(queries)).toEqual(new Set(["?problem_id=running-total", "?problem_id=bracket-depth"]));
});

test("a runner that stops mid-session says so and does not fall back", async ({ page, request, runtimeErrors }) => {
  await setMode(request, { stopDockerOnRun: true });
  await openCoding(page);
  await button(page, "Run").click();

  await expect(result(page).getByRole("alert")).toHaveText("The code did not run: Docker is not running");
  await expect(page.getByRole("radio", { name: /^Docker/ })).toBeDisabled();
  await expect(page.getByRole("radio", { name: /^Local/ })).not.toBeChecked();
  await expect(button(page, "Run")).toBeDisabled();
  expect((await runRequests(request)).map((body) => body.runner)).toEqual(["docker"]);

  // Chromium logs the refused run itself; nothing else may be logged.
  expect(runtimeErrors).toEqual([expect.stringMatching(RUN_REFUSED)]);
  runtimeErrors.length = 0;
});

test("switching language or problem keeps each one's code", async ({ page, request }) => {
  await openCoding(page);
  await editor(page, "Python").fill("python_draft = 1");

  await button(page, "JavaScript").click();
  await expect(editor(page, "JavaScript")).toContainText("function running_total(values)");
  await editor(page, "JavaScript").fill("const jsDraft = 1;");
  await button(page, "Run").click();
  await expect(result(page).getByText("ran javascript")).toBeVisible();

  await button(page, "Python").click();
  await expect(editor(page, "Python")).toHaveText("python_draft = 1");
  await expect(result(page).getByText("ran javascript")).toHaveCount(0);
  // Undo belongs to one draft: it must not bring the JavaScript code back.
  await editor(page, "Python").press("ControlOrMeta+z");
  await expect(editor(page, "Python")).toHaveText("python_draft = 1");

  await page.getByLabel("Problem", { exact: true }).selectOption("bracket-depth");
  await expect(editor(page, "Python")).toContainText("def bracket_depth(text)");
  await page.getByLabel("Problem", { exact: true }).selectOption("running-total");
  await expect(editor(page, "Python")).toHaveText("python_draft = 1");
  await button(page, "JavaScript").click();
  await expect(editor(page, "JavaScript")).toHaveText("const jsDraft = 1;");

  expect(await runRequests(request)).toEqual([
    expect.objectContaining({ language: "javascript", code: "const jsDraft = 1;" }),
  ]);
});

test("AI review is off on load, sends nothing while off, shows the disclosure first, then feedback", async ({ page, request }) => {
  const reviewSwitch = page.getByRole("switch", { name: "AI review" });
  const reviewCalls = async () => [
    ...(await callsTo(request, "/review")),
    ...(await callsTo(request, "/review/disclosure")),
  ];
  await openCoding(page);
  await expect(reviewSwitch).toHaveAttribute("aria-checked", "false");
  await expect(page.getByText("Off. Nothing is sent to any model.")).toBeVisible();
  await expect(button(page, "Review")).toHaveCount(0);
  await editor(page, "Python").fill("total = sum(values)");
  await button(page, "Run").click();
  await expect(result(page).getByRole("status")).toContainText("1 of 1 test passed");
  expect(await reviewCalls()).toEqual([]);

  await reviewSwitch.click();
  const disclosure = page.getByRole("region", { name: "What the review sends" });
  await expect(disclosure).toContainText("the problem's tests and reference solution");
  await expect(disclosure).toContainText("stays here");
  await page.getByRole("radio", { name: /^Kaggle/ }).check();
  await expect(disclosure).toContainText("off this machine");
  await expect(button(page, "Review")).toHaveCount(0);
  expect(await callsTo(request, "/review")).toEqual([]);

  await disclosure.getByRole("button", { name: "Use Kaggle for code reviews" }).click();
  await button(page, "Review").click();
  const feedback = page.getByRole("region", { name: "Review feedback" });
  await expect(feedback).toContainText("Edge cases missed");
  await expect(feedback).toContainText("An empty list.");
  expect((await callsTo(request, "/review")).map((call) => call.body)).toEqual([{
    problem_id: "running-total", language: "python", code: "total = sum(values)", provider: "kaggle",
    acknowledged: true,
  }]);

  await page.reload();
  await expect(page.getByRole("switch", { name: "AI review" })).toHaveAttribute("aria-checked", "false");
  await expect(button(page, "Review")).toHaveCount(0);
});

test("shows the problem and editor before the runners are known", async ({ page }) => {
  let releaseRunners!: () => void;
  const holdRunners = new Promise<void>((resolve) => {
    releaseRunners = resolve;
  });

  await page.route("**/api/interview/coding/runners", async (route) => {
    await holdRunners;
    await route.continue();
  });

  await page.goto("/interview/coding");
  await expect(page.getByRole("heading", { name: "Running total" })).toBeVisible();
  await expect(editor(page, "Python")).toBeVisible();
  await expect(page.getByText("Checking the runners…")).toBeVisible();
  await expect(button(page, "Run")).toBeDisabled();

  releaseRunners();
  await expect(page.getByRole("radio", { name: /^Docker/ })).toBeVisible();
  await expect(button(page, "Run")).toBeEnabled();
});
