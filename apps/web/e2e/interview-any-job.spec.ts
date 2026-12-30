import { expect, test, type Page, type Route } from "./silent";
import type { anyJobApi } from "../src/lib/anyjob-api";

test.use({ launchOptions: { args: ["--mute-audio"] } });

const ANSWER = "I moved the stock counts to a scanner because people kept misreading the labels.";
const ANY_JOB = "**/api/interview/any-job";
const SESSIONS = `${ANY_JOB}/sessions`;
type Session = Awaited<ReturnType<typeof anyJobApi.read>>;
const VOICES = [
  { id: "af_heart", name: "Heart", about: "American, warm" },
  { id: "bm_george", name: "George", about: "British, steady" },
];

/** A tenth of a second of silence. */
function silentWav(): Buffer {
  const rate = 24_000;
  const size = (rate / 10) * 2;
  const head = Buffer.alloc(44);
  head.write("RIFF", 0);
  head.writeUInt32LE(36 + size, 4);
  head.write("WAVEfmt ", 8);
  head.writeUInt32LE(16, 16);
  head.writeUInt16LE(1, 20);
  head.writeUInt16LE(1, 22);
  head.writeUInt32LE(rate, 24);
  head.writeUInt32LE(rate * 2, 28);
  head.writeUInt16LE(2, 32);
  head.writeUInt16LE(16, 34);
  head.write("data", 36);
  head.writeUInt32LE(size, 40);
  return Buffer.concat([head, Buffer.alloc(size)]);
}

function view(id: string, choice: Record<string, unknown>, turns: Session["turns"] = []) {
  return {
    id,
    snapshot_id: `job-${id}`,
    snapshot: {
      version: 1, mode: choice.mode, basis: choice.description ? "pasted" : "title_only", title: choice.title, level: choice.level,
      employer: choice.employer, location: "", language: choice.language, round: choice.round,
      minutes: choice.minutes, passages: [], facts: [], unknowns: ["the shift"],
    },
    role_map: null, detail: "Reading what this job needs.", turns, is_finished: false,
    opening_revision: 0, pending_reply: null,
    revision: Math.max(0, ...turns.map((turn) => ("revision" in turn ? turn.revision : 0))),
  } satisfies Omit<Session, "snapshot"> & { snapshot: unknown };
}

/** A stand-in for the API. It proves the page, not Qwen4, a real voice or a real microphone. */
async function mockApi(page: Page, { isReady = true } = {}) {
  const seen = { choices: [] as Record<string, unknown>[], ended: [] as string[], commits: [] as string[], heard: 0,
    spoken: [] as { voice: string; text: string }[] };
  const held: { release: () => Promise<void> }[] = [];
  const pending = new Map<string, Session["turns"]>();
  const committed = new Map<string, Session["turns"]>();
  let holdNext = false;

  await page.route(`${ANY_JOB}/memory`, (route) => route.fulfill({ json: { jobs: [], practices: [], broken: [] } }));
  await page.route(`${ANY_JOB}/voices`, (route) => route.fulfill({
    json: { is_ready: isReady, detail: isReady ? "" : "The voices are not installed.", default: "af_heart", voices: VOICES },
  }));
  await page.route(`${ANY_JOB}/speech`, (route) => {
    seen.spoken.push(route.request().postDataJSON() as { voice: string; text: string });
    return route.fulfill({ contentType: "audio/wav", body: silentWav() });
  });
  await page.route(SESSIONS, (route) => {
    const choice = route.request().postDataJSON() as Record<string, unknown>;
    seen.choices.push(choice);
    return route.fulfill({ status: 201, json: view(String(seen.choices.length), choice) });
  });
  await page.route(`${SESSIONS}/*`, (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-1) ?? "";
    if (route.request().method() === "DELETE") {
      seen.ended.push(id);
      return route.fulfill({ status: 204 });
    }
    return route.fulfill({ json: view(id, seen.choices[Number(id) - 1], committed.get(id)) });
  });
  await page.route(`${SESSIONS}/*/finish`, (route) => route.fulfill({
    json: { state: "judging" },
  }));
  await page.route(`${SESSIONS}/*/report`, (route) => route.fulfill({
    json: {
      state: "ready", score: 72, passed: true, critical_missed: [],
      criteria: [{
        skill: "Stock checks", level: 3, quote: ANSWER,
        why: "You explained why the labels were a problem.", next_step: "Say how you checked the change worked.",
      }],
      not_covered: ["Scheduling"],
    },
  }));
  await page.route(`${SESSIONS}/*/replies/*/*/commit`, (route) => {
    const path = new URL(route.request().url()).pathname.split("/sessions/")[1];
    seen.commits.push(path);
    const id = path.split("/")[0];
    const turns = pending.get(path);
    if (turns) committed.set(id, [...(committed.get(id) ?? []), ...turns]);
    return route.fulfill({ json: null });
  });
  await page.route(`${SESSIONS}/*/audio/*`, (route) => {
    seen.heard += 1;
    return route.fulfill({ json: { seq: seen.heard, text: ANSWER } });
  });
  await page.route(`${SESSIONS}/*/replies`, async (route: Route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2) ?? "";
    const { seq, revision, text } = route.request().postDataJSON() as { seq: number; revision: number; text: string };
    const words = seq === 0 ? `Hello, this is interview ${id}.` : `Reply ${seq} of interview ${id}: how did you check the scanner?`;
    const turn: Extract<Session["turns"][number], { move: string }> = {
      snapshot_id: `job-${id}`, seq, move: seq ? "probe" : "open", text: words,
      because: text ? "people kept misreading the labels" : "", skill_id: null, step: null,
    };
    pending.set(`${id}/replies/${seq}/${revision}/commit`, seq ? [{ seq, revision, text }, turn] : [turn]);
    const body = [{ type: "words", seq, revision, text: words }, { type: "done", seq, revision, turn }]
      .map((line) => `${JSON.stringify(line)}\n`).join("");
    const release = () => route.fulfill({ contentType: "application/x-ndjson", body }).catch(() => undefined);
    if (!holdNext) return release();
    holdNext = false;
    held.push({ release });
  });
  return { seen, held, holdNextReply: () => { holdNext = true; } };
}

/** The lesson's own answers over `mockApi`: Playwright tries the newest route first. */
async function mockLesson(page: Page) {
  await page.route(`${SESSIONS}/*`, (route) => {
    if (route.request().method() === "DELETE") return route.fallback();
    const id = new URL(route.request().url()).pathname.split("/").at(-1) ?? "";
    const skills = [{ id: "s1", name: "Stock checks", is_inferred: true }];
    return route.fulfill({ json: { ...view(id, { title: "Stock clerk", mode: "learn" }), role_map: { skills }, detail: "" } });
  });
  await page.route(`${SESSIONS}/*/replies`, (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2) ?? "";
    const { seq, revision } = route.request().postDataJSON() as { seq: number; revision: number };
    const text = seq ? "You moved the counts. What would you check first?" : "The count is off. What do you do?";
    const turn = {
      snapshot_id: `job-${id}`, seq, move: seq ? "hint" : "open", text, because: "", skill_id: "s1", step: seq ? "hint" : "try",
    };
    const lines = [{ type: "words", seq, revision, text }, { type: "done", seq, revision, turn }];
    return route.fulfill({ contentType: "application/x-ndjson", body: lines.map((line) => `${JSON.stringify(line)}\n`).join("") });
  });
  await page.route(`${SESSIONS}/*/finish`, (route) => route.fulfill({
    json: {
      state: "taught", without_help: [{ skill: "Labelling", note: "Shown once, but not yet in a new moment." }],
      with_help: [{ skill: "Stock checks", note: "" }], not_yet: [], not_reached: ["Scheduling"], try_first: "Stock checks",
    },
  }));
}

async function describeJob(page: Page, title: string, button: string) {
  await page.getByLabel("Job title").fill(title);
  await page.getByRole("button", { name: button }).click();
}

async function startAndAnswer(page: Page) {
  await page.goto("/interview/any-job");
  await describeJob(page, "Stock clerk", "Start practice");
  const transcript = page.getByRole("list", { name: "Transcript" });
  await expect(transcript).toContainText("Hello, this is interview 1.");
  await page.getByLabel("Your answer").fill(ANSWER);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(transcript).toContainText("Reply 1 of interview 1");
  return transcript;
}

test("reloading offers to continue a practice and restores the transcript silently", async ({ page }) => {
  const { seen } = await mockApi(page);
  await page.addInitScript(() => {
    const attempts = { microphone: 0, speech: 0 };
    Object.assign(window, { attempts });
    navigator.mediaDevices.getUserMedia = async () => {
      attempts.microphone += 1;
      throw new DOMException("Microphone is disabled in this test.", "NotAllowedError");
    };
    window.speechSynthesis.speak = () => { attempts.speech += 1; };
  });
  const transcript = await startAndAnswer(page);
  await expect.poll(() => seen.commits).toEqual(["1/replies/0/0/commit", "1/replies/1/1/commit"]);
  await expect(page.getByRole("status").filter({ hasText: "Your turn" })).toBeVisible();
  const spoken = seen.spoken.length;

  await page.reload();
  const resume = page.getByRole("button", { name: "Continue", exact: true });
  await expect(resume).toBeVisible();
  await expect(page.getByRole("button", { name: "End it", exact: true })).toBeVisible();
  await expect(transcript).toHaveCount(0);
  expect(seen.spoken).toHaveLength(spoken);
  expect(seen.ended).toEqual([]);

  await resume.click();
  await expect(transcript).toContainText("Hello, this is interview 1.");
  await expect(transcript).toContainText(ANSWER);
  await expect(transcript).toContainText("Reply 1 of interview 1");
  expect(seen.spoken).toHaveLength(spoken);
  expect(await page.evaluate(() => Reflect.get(window, "attempts"))).toEqual({ microphone: 0, speech: 0 });

  await page.getByLabel("Your answer").fill("I counted a second shelf by hand to check the scanner.");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(transcript).toContainText("Reply 2 of interview 1");
});

test("ending an open practice after reload sends one DELETE and returns to the form", async ({ page }) => {
  const { seen } = await mockApi(page);
  await startAndAnswer(page);
  await page.reload();
  const end = page.getByRole("button", { name: "End it", exact: true });
  await expect(end).toBeVisible();
  expect(seen.ended).toEqual([]);
  await end.click();
  await expect(page.getByLabel("Job title")).toBeVisible();
  expect(seen.ended).toEqual(["1"]);

  await page.reload();
  await expect(page.getByLabel("Job title")).toBeVisible();
  await expect(end).toHaveCount(0);
  expect(seen.ended).toEqual(["1"]);
});

test("a missing saved practice shows an explanation and the form", async ({ page }) => {
  await mockApi(page);
  await startAndAnswer(page);
  await page.route(`${SESSIONS}/1`, (route) => route.request().method() === "GET"
    ? route.fulfill({ status: 404, json: { detail: "Practice not found." } })
    : route.fallback());

  await page.reload();
  await expect(page.getByText("That practice is no longer open.")).toBeVisible();
  await expect(page.getByLabel("Job title")).toBeVisible();
});

test("a finished practice explains the JSON and downloads it with a dated filename", async ({ page }) => {
  await mockApi(page);
  await startAndAnswer(page);
  await page.getByRole("button", { name: "End practice" }).click();

  const save = page.getByRole("link", { name: "Save this practice" });
  const description = "The JSON file includes the job, your spoken answers as text, the interviewer’s replies, any résumé lines used, and feedback when available. It contains no audio.";
  await expect(page.getByText(description, { exact: true })).toBeVisible();
  await expect(save).toHaveAccessibleDescription(description);

  // The browser downloads by itself, past `page.route`: the stand-in server answers this one.
  const downloaded = page.waitForEvent("download");
  await save.click();
  expect((await downloaded).suggestedFilename()).toMatch(/2026-12-28.*\.json$/);
});

test("a typed answer gets a follow-up with its reason, and a job change drops a late reply", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const api = await mockApi(page);
  await page.goto("/setup");
  await page.getByRole("link", { name: "Any job" }).click();
  await page.getByLabel("Job description").fill("Count stock. Keep the shelves right.");
  await describeJob(page, "Stock clerk", "Start practice");

  const transcript = page.getByRole("list", { name: "Transcript" });
  await expect(transcript).toContainText("Hello, this is interview 1.");
  await expect(page.getByText("Practice only", { exact: true })).toBeVisible();
  expect(api.seen.choices[0]).toMatchObject({ title: "Stock clerk", minutes: 15, language: "English" });

  await page.getByLabel("Your answer").fill(ANSWER);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(transcript).toContainText("Reply 1 of interview 1");
  await expect(transcript).toContainText("Because you said: “people kept misreading the labels”");
  await expect(transcript).toContainText(/\d+ ms from Send/);
  await expect.poll(() => api.seen.commits).toEqual(["1/replies/0/0/commit", "1/replies/1/1/commit"]);

  await expect(page.getByRole("status").filter({ hasText: "Your turn" })).toBeVisible({ timeout: 20_000 });
  api.holdNextReply();
  await page.getByLabel("Your answer").fill("Then I trained the evening team on it.");
  await page.getByLabel("Your answer").press("Enter");
  await expect.poll(() => api.held.length).toBe(1);

  await page.getByRole("button", { name: "Change the job" }).click();
  await describeJob(page, "Night nurse", "Start with this job");
  await expect(transcript).toContainText("Hello, this is interview 2.");
  expect(api.seen.ended).toEqual(["1"]);
  await api.held[0].release();
  await page.waitForTimeout(300);
  await expect(transcript).not.toContainText("interview 1");
  await expect(page.getByRole("heading", { name: /Night nurse/ })).toBeVisible();
  expect(errors).toEqual([]);
});

test("a spoken answer is asked about once the talking stops", async ({ page }) => {
  const api = await mockApi(page);
  await page.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = async () => {
      const context = new AudioContext();
      const tone = context.createOscillator();
      const volume = context.createGain();
      const out = context.createMediaStreamDestination();
      volume.gain.value = 0;
      tone.connect(volume).connect(out);
      tone.start();
      (window as Window & { talk?: (on: boolean) => void }).talk = (on) => { volume.gain.value = on ? 0.4 : 0; };
      return out.stream;
    };
  });
  const talk = (on: boolean) =>
    page.evaluate((value) => (window as Window & { talk?: (on: boolean) => void }).talk?.(value), on);

  await page.goto("/interview/any-job");
  await describeJob(page, "Stock clerk", "Start practice");
  await expect(page.getByRole("status").filter({ hasText: "Your turn" })).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Turn the microphone on" }).click();
  await expect(page.getByRole("button", { name: "Turn the microphone off" })).toBeVisible();
  await page.waitForTimeout(800);
  expect(api.seen.heard).toBe(0);
  await talk(true);
  await page.waitForTimeout(1_200);
  await talk(false);

  const transcript = page.getByRole("list", { name: "Transcript" });
  await expect(transcript).toContainText(ANSWER);
  await expect(transcript).toContainText("Reply 1 of interview 1");
  await expect(transcript).toContainText(/\d+ ms from your last sound/);
  console.log((await transcript.innerText()).match(/[\d,]+ ms from your last sound.*/)?.[0]);
  await page.screenshot({ path: process.env.ANYJOB_SHOT ?? "test-results/any-job.png", fullPage: true });
});

test("the picked voice is kept after a reload and speaks the interview", async ({ page }) => {
  const api = await mockApi(page);
  await page.goto("/interview/any-job");
  const picker = page.getByLabel("Interviewer's voice");
  await expect(picker).toHaveValue("af_heart");
  await picker.selectOption("bm_george");
  await page.reload();
  await expect(picker).toHaveValue("bm_george");

  await page.getByRole("button", { name: "Listen to this voice" }).click();
  await expect.poll(() => api.seen.spoken).toEqual([
    { voice: "bm_george", text: "Hello, I'll be your interviewer today. Shall we start?" },
  ]);
  await describeJob(page, "Stock clerk", "Start practice");
  await expect(page.getByRole("status").filter({ hasText: "Your turn" })).toBeVisible();
  expect(api.seen.spoken[1]).toMatchObject({ voice: "bm_george", text: expect.stringContaining("Hello") });

  await page.getByRole("button", { name: "Change the job" }).click();
  await picker.selectOption("af_heart");
  await page.getByLabel("Your answer").fill(ANSWER);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect.poll(() => api.seen.spoken.at(-1)?.voice).toBe("af_heart");
});

test("without the voices, the form says why and offers no choice", async ({ page }) => {
  await mockApi(page, { isReady: false });
  await page.goto("/interview/any-job");
  await expect(page.getByText("The voices are not installed.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Listen to this voice" })).toHaveCount(0);
});

test("ending practice shows the score, evidence, and the original transcript", async ({ page }) => {
  const api = await mockApi(page);
  await page.goto("/setup");
  await page.getByRole("link", { name: "Any job" }).click();
  await describeJob(page, "Stock clerk", "Start practice");

  const transcript = page.getByRole("list", { name: "Transcript" });
  await expect(transcript).toContainText("Hello, this is interview 1.");
  await page.getByLabel("Your answer").fill(ANSWER);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(transcript).toContainText("Reply 1 of interview 1");
  await page.getByRole("button", { name: "End practice" }).click();

  const heading = page.getByRole("heading", { name: "Practice results" });
  const results = page.getByRole("region", { name: "Practice results" });
  await expect(heading).toBeFocused();
  await expect(results.getByText("Reading your answers.")).toBeVisible();
  await expect(results.getByText("72 of 100. The pass mark is 70.")).toBeVisible();
  await expect(results.getByText(ANSWER, { exact: false })).toBeVisible();
  await expect(results.getByText("Scheduling", { exact: true })).toBeVisible();
  await expect(transcript).toContainText(ANSWER);

  // Still on the server, so it can be saved, and shown again after a reload.
  await page.reload();
  await page.getByRole("button", { name: "Show the result" }).click();
  await expect(results.getByText("72 of 100. The pass mark is 70.")).toBeVisible();
  expect(api.seen.ended).toEqual([]);

  await results.getByRole("button", { name: "Practise again" }).click();
  await expect.poll(() => api.seen.ended).toEqual(["1"]);
  await expect(transcript).toContainText("Hello, this is interview 2.");
  expect(api.seen.choices[1]).toEqual(api.seen.choices[0]);
});

test("choosing Teach me starts a lesson and shows its step", async ({ page }) => {
  const api = await mockApi(page);
  await mockLesson(page);
  await page.goto("/interview/any-job");
  await expect(page.getByRole("radio", { name: "Interview me" })).toBeChecked();
  await expect(page.getByLabel("Round")).toBeVisible();
  await page.getByRole("radio", { name: "Teach me" }).check();
  await expect(page.getByLabel("Round")).toHaveCount(0);
  await describeJob(page, "Stock clerk", "Start practice");

  await expect(page.getByText("Stock checks: Try it without help")).toBeVisible();
  expect(api.seen.choices[0].mode).toBe("learn");
  await page.getByLabel("Your answer").fill(ANSWER);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Stock checks: Try again with a hint")).toBeVisible();
});

test("a lesson ends with what was shown and what to try first, and no score", async ({ page }) => {
  const api = await mockApi(page);
  await mockLesson(page);
  await page.goto("/interview/any-job");
  await page.getByRole("radio", { name: "Teach me" }).check();
  await describeJob(page, "Stock clerk", "Start practice");
  await expect(page.getByRole("list", { name: "Transcript" })).toContainText("The count is off.");
  await page.getByRole("button", { name: "End practice" }).click();

  const summary = page.getByRole("region", { name: "What you practised" });
  await expect(page.getByRole("heading", { name: "What you practised" })).toBeFocused();
  await expect(summary.getByText("Next time, try this first: Stock checks.")).toBeVisible();
  await expect(summary.getByRole("heading", { level: 3 })).toHaveText([
    "Shown without help", "Shown with help", "Not reached in this lesson",
  ]);
  await expect(page.getByText("of 100")).toHaveCount(0);
  expect(api.seen.ended).toEqual([]);
});
