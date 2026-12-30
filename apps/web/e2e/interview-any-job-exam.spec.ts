import { expect, test, type Page } from "./silent";
import type { ExamFault, ExamState } from "../src/lib/anyjob-exam";

test.use({ launchOptions: { args: ["--mute-audio"] } });

const ROOT = "**/api/interview/any-job";
const JOB = "Stock Lead";
const QUESTION = "How would you check the stock count?";
const brief = {
  spec_id: "spec", minutes: 15, pass_mark: 75,
  skills: [{ name: "Accuracy", weight: 3, is_must_pass: true }],
  rules: ["Answer each question in your own words."],
};

function wav() {
  const rate = 24_000;
  const size = rate / 5;
  const data = Buffer.alloc(44 + size);
  data.write("RIFF", 0);
  data.writeUInt32LE(data.length - 8, 4);
  data.write("WAVEfmt ", 8);
  data.writeUInt32LE(16, 16);
  data.writeUInt16LE(1, 20);
  data.writeUInt16LE(1, 22);
  data.writeUInt32LE(rate, 24);
  data.writeUInt32LE(rate * 2, 28);
  data.writeUInt16LE(2, 32);
  data.writeUInt16LE(16, 34);
  data.write("data", 36);
  data.writeUInt32LE(size, 40);
  return data;
}

async function mockExam(page: Page, options: { fail?: boolean; history?: boolean } = {}) {
  let state: ExamState = "ready";
  let id = "session";
  let failed = false;
  let finished = false;
  let sealed = false;
  const seen = {
    events: [] as string[], faults: [] as ExamFault[], choices: [] as unknown[], allowSeal: () => { sealed = true; },
  };
  const view = () => ({
    id, snapshot_id: "job",
    snapshot: { title: JOB, mode: "exam", basis: "title_only", language: "English", minutes: 15 },
    role_map: null, detail: "", is_finished: finished,
    turns: [], opening_revision: 0, revision: 0, pending_reply: null,
    exam: {
      state: sealed ? "sealed" : state, brief, seconds_left: 893,
      disruptions: seen.faults.map((kind) => ({ kind, at_s: 7, lasted_s: 2 })),
      sealed_id: sealed ? "sealed" : null,
    },
  });
  await page.route(`${ROOT}/memory`, (route) => route.fulfill({ json: { jobs: [], practices: [], broken: [] } }));
  await page.route(`${ROOT}/example`, (route) => route.fulfill({ json: null }));
  await page.route(`${ROOT}/voices`, (route) => route.fulfill({
    json: { is_ready: true, detail: "", default: "af_heart", voices: [{ id: "af_heart", name: "Heart", about: "" }] },
  }));
  await page.route(`${ROOT}/speech`, (route) => {
    seen.events.push("speech");
    return route.fulfill({ contentType: "audio/wav", body: wav() });
  });
  await page.route(`${ROOT}/exams`, (route) => route.fulfill({
    json: { readiness: null, broken: [], exams: options.history ? [
      { id: "older", title: JOB, ended_at: "2026-12-20T14:00:00Z", score: 83, passed: true, state: "ready", repeat_of: null },
    ] : [] },
  }));
  await page.route(`${ROOT}/exams/sealed`, (route) => route.fulfill({
    json: { id: "sealed", spec: { rubric: { pass_mark: 75 } }, ended_by: "stopped", disruptions: [],
      report: { state: "ready", score: 83, passed: true, detail: "", critical_missed: [], criteria: [], not_covered: [] } },
  }));
  await page.route(`${ROOT}/sessions`, (route) => {
    const choice = route.request().postDataJSON();
    seen.choices.push(choice);
    if (choice.repeat_of) id = "repeat";
    return route.fulfill({ status: 201, json: view() });
  });
  await page.route(`${ROOT}/sessions/*`, (route) => route.fulfill({ json: view() }));
  await page.route(`${ROOT}/sessions/*/exam/*`, (route) => {
    const action = route.request().url().split("/").at(-1);
    if (action === "pause") seen.faults.push(route.request().postDataJSON().kind);
    seen.events.push(String(action));
    state = action === "pause" ? "paused" : "running";
    return route.fulfill({ json: view() });
  });
  await page.route(`${ROOT}/sessions/*/replies`, (route) => {
    seen.events.push("reply");
    const { seq, revision } = route.request().postDataJSON();
    if (options.fail && !failed) {
      failed = true;
      return route.fulfill({ contentType: "application/x-ndjson", body: '{"type":"error","message":"Reply failed."}\n' });
    }
    const turn = { snapshot_id: "job", seq, text: QUESTION, because: "Hidden reason", move: "open", skill_id: "accuracy", step: null };
    return route.fulfill({
      contentType: "application/x-ndjson",
      body: JSON.stringify({ type: "done", seq, revision, turn }) + "\n",
    });
  });
  await page.route(`${ROOT}/sessions/*/replies/*/*/commit`, (route) => route.fulfill({ json: null }));
  await page.route(`${ROOT}/sessions/*/finish`, (route) => {
    finished = true;
    state = "grading";
    return route.fulfill({ json: { state: "judging" } });
  });
  return seen;
}

async function prepare(page: Page) {
  await page.goto("/interview/any-job");
  await page.getByRole("radio", { name: "Test me" }).check();
  await page.getByLabel("Job title").fill(JOB);
  await expect(page.getByLabel("Round")).toBeVisible();
  await expect(page.getByLabel("Minutes")).toBeVisible();
  await page.getByRole("button", { name: "Prepare the exam" }).click();
  await expect(page.getByRole("heading", { name: "Before the exam" })).toBeVisible();
}

test("the examiner waits for Start to speak or offer a microphone", async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
      value: () => {
        document.documentElement.dataset.microphoneOpened = "true";
        return Promise.reject(new Error("Unexpected microphone request"));
      },
    });
  });
  const seen = await mockExam(page);
  await prepare(page);
  await expect(page.getByText("Accuracy · 3 · must pass")).toBeVisible();
  await expect(page.locator("html[data-microphone-opened]")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Turn the microphone on" })).toHaveCount(0);
  expect(seen.events).toEqual([]);
  await page.getByRole("button", { name: "Start the exam" }).click();
  await expect.poll(() => seen.events.slice(0, 3)).toEqual(["start", "reply", "speech"]);
  await expect(page.getByText("Hidden reason")).toHaveCount(0);
  await expect(page.getByText("Accuracy")).toHaveCount(0);
});

test("a failed reply stops the clock and Continue asks again", async ({ page }) => {
  const seen = await mockExam(page, { fail: true });
  await prepare(page);
  await page.getByRole("button", { name: "Start the exam" }).click();
  await expect(page.getByText("The clock is stopped: the examiner could not reply. This does not count against you.")).toBeVisible();
  expect(seen.faults).toEqual(["model"]);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect.poll(() => seen.events.filter((event) => event === "reply")).toHaveLength(2);
  await expect(page.getByText(QUESTION)).toBeVisible();
});

test("reloading a running exam pauses it before any speech resumes", async ({ page }) => {
  const seen = await mockExam(page);
  await prepare(page);
  await page.getByRole("button", { name: "Start the exam" }).click();
  await expect.poll(() => seen.events.filter((event) => event === "speech")).toHaveLength(1);
  await page.reload();
  await expect(page.getByText("The clock is stopped: the page was reloaded. This does not count against you.")).toBeVisible();
  expect(seen.faults).toEqual(["page"]);
  expect(seen.events.filter((event) => event === "speech")).toHaveLength(1);
});

test("an ended exam displays its grade only after it is sealed", async ({ page }) => {
  const seen = await mockExam(page);
  await prepare(page);
  await page.getByRole("button", { name: "Start the exam" }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "End the exam" }).click();
  await expect(page.getByText("Marking and storing your result.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Exam result" })).toHaveCount(0);
  seen.allowSeal();
  await expect(page.getByRole("heading", { name: "Exam result" })).toBeVisible();
  await expect(page.getByText("Passed", { exact: true })).toBeVisible();
  await expect(page.getByText("You ended the exam early.")).toBeVisible();
});

test("Take it again asks the server for a new exam linked to the old result", async ({ page }) => {
  const seen = await mockExam(page, { history: true });
  await page.goto("/interview/any-job");
  await page.getByRole("region", { name: "Earlier exams" }).getByRole("button", { name: "Take it again" }).click();
  await expect(page.getByRole("heading", { name: "Before the exam" })).toBeVisible();
  expect(seen.choices).toEqual([{ mode: "exam", repeat_of: "older" }]);
  expect(seen.events).toEqual([]);
});
