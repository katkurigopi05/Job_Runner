import { expect, test, type Page } from "./silent";
import type { Memory } from "../src/lib/anyjob-memory";

test.use({ launchOptions: { args: ["--mute-audio"] } });

const ROOT = "**/api/interview/any-job";
const QUESTION = "A new shop calls. The board still hums. What do you do?";
const MEMORY: Memory = {
  jobs: [
    {
      key: "electrician", title: "Electrician", level: "", employer: "North Power", last_on: "2026-12-21", interview_on: null,
      today: [
        { skill: "Safe isolation", kind: "recall", why: "Due since 23 December. You last practised it on 21 December." },
        { skill: "Finding a fault", kind: "weak", why: "Your last answer did not show it yet." },
      ],
      skills: [
        { name: "Safe isolation", standing: "alone", quote: "I lock it off first", times: 2, last_on: "2026-12-21", due_on: "2026-12-31" },
        { name: "Finding a fault", standing: "not_yet", quote: "", times: 1, last_on: "2026-12-21", due_on: "2026-12-22" },
        { name: "Keeping records", standing: null, quote: "", times: 0, last_on: null, due_on: null },
      ],
    },
  ],
  practices: [{ id: "p1", job_key: "electrician", title: "Electrician", mode: "learn", ended_at: "2026-12-21T19:00:00Z" }],
  broken: [],
};

/** A stand-in for the API. It proves the page, not the memory or Qwen4. */
async function mockApi(page: Page) {
  const seen = { reads: 0, started: [] as unknown[], dates: [] as unknown[], deleted: [] as string[] };
  const session = {
    id: "d1", snapshot_id: "job-d1", detail: "", is_finished: false, turns: [], opening_revision: 0, revision: 0, pending_reply: null,
    snapshot: {
      version: 1, mode: "daily", basis: "pasted", title: "Electrician", level: "", employer: "North Power", location: "",
      language: "English", round: "first interview", minutes: 8, passages: [], facts: [], unknowns: [],
    },
    role_map: { skills: [{ id: "s1", name: "Safe isolation", is_inferred: true }] },
  };
  await page.route(`${ROOT}/example`, (route) => route.fulfill({ json: null }));
  await page.route(`${ROOT}/exams`, (route) => route.fulfill({ json: { exams: [], readiness: null, broken: [] } }));
  await page.route(`${ROOT}/voices`, (route) => route.fulfill({ json: { is_ready: false, detail: "Not installed.", default: "", voices: [] } }));
  await page.route(`${ROOT}/memory`, (route) => {
    seen.reads += 1;
    return route.fulfill({ json: seen.deleted.length ? { jobs: [], practices: [], broken: [] } : MEMORY });
  });
  await page.route(`${ROOT}/memory/daily`, (route) => {
    seen.started.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: session });
  });
  await page.route(`${ROOT}/memory/jobs/*/interview-date`, (route) => {
    seen.dates.push(route.request().postDataJSON());
    return route.fulfill({ status: 204 });
  });
  await page.route(`${ROOT}/memory/practices/*`, (route) => {
    seen.deleted.push(new URL(route.request().url()).pathname.split("/").at(-1) ?? "");
    return route.fulfill({ status: 204 });
  });
  await page.route(`${ROOT}/sessions/*`, (route) => route.fulfill({ json: session }));
  await page.route(`${ROOT}/sessions/*/replies`, (route) => {
    const turn = { snapshot_id: "job-d1", seq: 0, move: "open", text: QUESTION, because: "", skill_id: "s1", step: "transfer" };
    const lines = [{ type: "words", seq: 0, revision: 0, text: QUESTION }, { type: "done", seq: 0, revision: 0, turn }];
    return route.fulfill({ contentType: "application/x-ndjson", body: lines.map((line) => `${JSON.stringify(line)}\n`).join("") });
  });
  await page.route(`${ROOT}/sessions/*/replies/*/*/commit`, (route) => route.fulfill({ json: null }));
  await page.route(`${ROOT}/sessions/*/finish`, (route) => route.fulfill({
    json: {
      state: "taught", without_help: [{ skill: "Safe isolation", note: "" }], with_help: [], not_yet: [],
      not_reached: ["Finding a fault"], try_first: "Finding a fault",
      next: { on: "2027-01-05", skill: "Safe isolation", action: "Nothing to repeat today." },
    },
  }));
  return seen;
}

test("today's practice says why each skill was chosen and ends with the day to come back", async ({ page }) => {
  const seen = await mockApi(page);
  await page.goto("/interview/any-job");
  const panel = page.getByRole("region", { name: "Today’s practice" });
  await expect(panel.getByRole("list", { name: "Today’s questions" }).getByRole("listitem")).toHaveText([
    "Safe isolationDue since 23 December. You last practised it on 21 December.",
    "Finding a faultYour last answer did not show it yet.",
  ]);
  await panel.getByRole("button", { name: "Start today’s practice" }).click();
  await expect(page.getByRole("list", { name: "Transcript" })).toContainText(QUESTION);
  expect(seen.started).toEqual([{ job_key: "electrician" }]);

  await page.getByRole("button", { name: "End practice" }).click();
  const summary = page.getByRole("region", { name: "What you practised" });
  await expect(summary.getByText("Safe isolation comes back on 5 January.")).toBeVisible();
  await expect(page.getByText("of 100")).toHaveCount(0);
  await summary.getByRole("button", { name: "Choose another practice" }).click();
  await expect(panel).toBeVisible();
  expect(seen.reads).toBeGreaterThan(1);
});

test("a reload offers to continue the daily practice", async ({ page }) => {
  await mockApi(page);
  await page.goto("/interview/any-job");
  await page.getByRole("button", { name: "Start today’s practice" }).click();
  await expect(page.getByRole("list", { name: "Transcript" })).toContainText(QUESTION);
  await page.reload();
  await expect(page.getByText("You have an open daily practice.")).toBeVisible();
});

test("the memory shows the person's own words, takes an interview date and can be deleted", async ({ page }) => {
  const seen = await mockApi(page);
  page.on("dialog", (dialog) => void dialog.accept());
  await page.goto("/interview/any-job");
  const panel = page.getByRole("region", { name: "Today’s practice" });
  await panel.getByText("What is remembered for this job").click();
  await expect(panel.getByText("You said: “I lock it off first”")).toBeVisible();
  await expect(panel.getByText("Shown without help. Practised 2 times. Comes back on 31 December.")).toBeVisible();
  await expect(panel.getByText("Not practised yet.")).toBeVisible();

  await panel.getByLabel("Interview date").fill("2027-01-08");
  await panel.getByLabel("Interview date").blur();
  await expect.poll(() => seen.dates).toEqual([{ on: "2027-01-08" }]);

  await panel.getByText("Saved practices (1)").click();
  await expect(panel.getByRole("link", { name: "Download all as one file" })).toBeVisible();
  await panel.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(panel.getByText("Finish a practice below first.", { exact: false })).toBeVisible();
  expect(seen.deleted).toEqual(["p1"]);
});
