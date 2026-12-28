import path from "node:path";
import { test as base, expect, type APIRequestContext, type Page } from "./silent";
import type { PartialTranscript } from "../src/lib/interview-live";

const WAV_FIXTURE = path.resolve(__dirname, "fixtures/answer-sample.wav");
const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

base.use({
  launchOptions: {
    args: ["--mute-audio", 
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
      `--use-file-for-fake-audio-capture=${WAV_FIXTURE}`,
    ],
  },
});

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

interface RecordedCall {
  method: string;
  path: string;
  query: string;
  body: Record<string, unknown> | null;
}

async function getCalls(request: APIRequestContext): Promise<RecordedCall[]> {
  return (await (await request.get(`${apiOrigin}/__calls`)).json()) as RecordedCall[];
}

async function setInsightsMode(request: APIRequestContext, mode: Record<string, unknown>) {
  expect(
    (await request.post(`${apiOrigin}/__live-insights-mode`, { data: mode })).ok(),
  ).toBeTruthy();
}

async function installSpeechStub(page: Page) {
  await page.addInitScript(() => {
    const localVoice = {
      voiceURI: "com.apple.voice.local.Samantha",
      name: "Samantha (Local)",
      lang: "en-US",
      localService: true,
      default: true,
    };
    class FakeUtterance {
      text: string;
      voice: typeof localVoice | null = null;
      lang = "en-US";
      rate = 1;
      pitch = 1;
      volume = 1;
      onstart: ((ev: unknown) => void) | null = null;
      onend: ((ev: unknown) => void) | null = null;
      onerror: ((ev: unknown) => void) | null = null;
      constructor(text = "") {
        this.text = text;
      }
    }
    const timers: number[] = [];
    const fakeSynth = {
      speaking: false,
      pending: false,
      paused: false,
      onvoiceschanged: null as (() => void) | null,
      addEventListener() {},
      removeEventListener() {},
      getVoices() {
        return [localVoice];
      },
      cancel() {
        this.speaking = false;
        while (timers.length > 0) window.clearTimeout(timers.pop());
      },
      speak(utterance: FakeUtterance) {
        this.speaking = true;
        utterance.onstart?.({});
        timers.push(
          window.setTimeout(() => {
            this.speaking = false;
            utterance.onend?.({});
          }, 50),
        );
      },
    };
    Object.defineProperty(window, "SpeechSynthesisUtterance", {
      configurable: true,
      writable: true,
      value: FakeUtterance,
    });
    Object.defineProperty(window, "speechSynthesis", {
      configurable: true,
      writable: true,
      value: fakeSynth,
    });
  });
}

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("navigation exposes Analytics, Questions, and Learning under Interview with accurate aria-current", async ({
  page,
}) => {
  await page.goto("/interview/live");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: "Interview", exact: true })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await expect(nav.getByRole("link", { name: "Analytics", exact: true })).not.toHaveAttribute(
    "aria-current",
    "page",
  );

  for (const [label, urlPattern, heading] of [
    ["Analytics", /\/interview\/analytics$/, "Interview Analytics"],
    ["Questions", /\/interview\/questions$/, "Question Bank"],
    ["Learning", /\/interview\/learning$/, "Learning Plan"],
  ] as const) {
    await nav.getByRole("link", { name: label, exact: true }).click();
    await expect(page).toHaveURL(urlPattern);
    await expect(page.locator("main h1")).toHaveText(heading);
    await expect(nav.getByRole("link", { name: label, exact: true })).toHaveAttribute(
      "aria-current",
      "page",
    );
    await expect(nav.getByRole("link", { name: "Interview", exact: true })).not.toHaveAttribute(
      "aria-current",
      "page",
    );
  }
});

test("analytics renders trends, by_type table, weakest cards, and empty state", async ({
  page,
  request,
}) => {
  await page.goto("/interview/analytics");
  await expect(page.locator("main h1")).toHaveText("Interview Analytics");
  await expect(page.getByText("4 sessions", { exact: true })).toBeVisible();
  await expect(page.getByText("12 answers", { exact: true })).toBeVisible();

  for (const testId of ["trend-wpm", "trend-fillers", "trend-star", "trend-answered"]) {
    await expect(page.getByTestId(testId).locator("svg[role='img']")).toBeVisible();
  }

  // WPM trend contains a null gap in the middle, so it splits into 2 SVG path segments.
  await expect(page.getByTestId("trend-wpm").locator("svg path")).toHaveCount(2);

  const table = page.getByTestId("analytics-by-type-table");
  await expect(table.getByText("Behavioral", { exact: true })).toBeVisible();
  await expect(table.getByText("Technical", { exact: true })).toBeVisible();

  const weakest = page.getByTestId("analytics-weakest-list");
  await expect(weakest.locator("article")).toHaveCount(3);
  await expect(weakest.getByText("Filler words", { exact: true })).toBeVisible();

  // Empty state
  await setInsightsMode(request, { history: "insufficient" });
  await page.reload();
  await expect(page.getByTestId("analytics-empty")).toBeVisible();
  await expect(page.getByText("No completed sessions yet")).toBeVisible();
});

test("question bank supports filters, paging, 10-question cap, Practise these, and empty state", async ({
  page,
  request,
}) => {
  await installSpeechStub(page);
  await page.goto("/interview/questions");
  await expect(page.locator("main h1")).toHaveText("Question Bank");

  // First page shows 20 of 25
  await expect(page.getByTestId("questions-pagination-summary")).toHaveText("Showing 1–20 of 25");
  await expect(page.getByText("Never answered").first()).toBeVisible();

  // Paging
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(page.getByTestId("questions-pagination-summary")).toHaveText("Showing 21–25 of 25");
  await page.getByRole("button", { name: "Previous", exact: true }).click();
  await expect(page.getByTestId("questions-pagination-summary")).toHaveText("Showing 1–20 of 25");

  // 10-question cap disables remaining checkboxes
  const checkboxes = page.getByTestId("questions-table").locator("tbody input[type='checkbox']");
  for (let i = 0; i < 10; i += 1) {
    await checkboxes.nth(i).check();
  }
  await expect(page.getByTestId("practice-selection-count")).toHaveText("10 / 10 selected");
  await expect(page.getByTestId("practice-selection-cap")).toBeVisible();
  await expect(checkboxes.nth(10)).toBeDisabled();

  // Clear selection, filter to technical + debugging, and start practice
  await page.getByRole("button", { name: "Clear selection", exact: true }).click();
  await page.getByLabel("Type").selectOption("technical");
  await page.getByLabel("Topic").fill("debugging");
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(page.getByTestId("questions-pagination-summary")).toHaveText("Showing 1–1 of 1");
  await expect(page.getByText(/steady memory leak/i)).toBeVisible();

  await checkboxes.first().check();
  await page.getByRole("button", { name: "Clear", exact: true }).click();
  await page.getByRole("checkbox", { name: /production bug you diagnosed/i }).check();
  await page.getByRole("button", { name: "Practise these", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=00000000-0000-4000-8500-000000000001/);

  const calls = await getCalls(request);
  const practiceCall = calls.find(
    (c) => c.method === "POST" && c.path === "/interview/live/practice",
  );
  expect(practiceCall?.body?.question_keys).toEqual(["tech-memory-16", "beh-incident-1"]);

  // Chosen bank question is shown on the live screen
  await expect(page.getByText(/steady memory leak/i).first()).toBeVisible();

  // Empty state
  await setInsightsMode(request, { emptyQuestions: true });
  await page.goto("/interview/questions");
  await expect(page.getByTestId("questions-empty")).toBeVisible();
});

test("bank ignores stale pages and clamps an offset when the bank shrinks", async ({ page }) => {
  const oldPageHeld = Promise.withResolvers<void>();
  const releaseOldPage = Promise.withResolvers<void>();
  const oldPageReleased = Promise.withResolvers<void>();
  let shrinkBank = false;

  await page.route("**/api/interview/questions?*", async (route) => {
    const url = new URL(route.request().url());
    if (shrinkBank) {
      url.searchParams.set("type", "technical");
      await route.fulfill({ response: await route.fetch({ url: url.href }) });
    } else if (!url.searchParams.has("type") && url.searchParams.get("offset") === "20") {
      const response = await route.fetch();
      oldPageHeld.resolve();
      await releaseOldPage.promise;
      await route.fulfill({ response });
      oldPageReleased.resolve();
    } else {
      await route.continue();
    }
  });

  await page.goto("/interview/questions");
  const summary = page.getByTestId("questions-pagination-summary");
  const next = page.getByRole("button", { name: "Next", exact: true });
  const type = page.getByLabel("Type");
  await expect(summary).toHaveText("Showing 1–20 of 25");
  await next.click();
  await oldPageHeld.promise;
  try {
    await type.selectOption("technical");
    await expect(summary).toHaveText("Showing 1–8 of 8");
  } finally {
    releaseOldPage.resolve();
  }
  await oldPageReleased.promise;
  await page.evaluate(() => new Promise((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(resolve));
  }));
  await expect(summary).toHaveText("Showing 1–8 of 8");
  await expect(next).toBeDisabled();

  await type.selectOption("");
  await expect(summary).toHaveText("Showing 1–20 of 25");
  shrinkBank = true;
  await next.click();
  await expect(summary).toHaveText("Showing 1–8 of 8");
  await expect(next).toBeDisabled();
  await expect(page.getByRole("button", { name: "Previous", exact: true })).toBeDisabled();
});

test("learning plan renders focus cards, launches Practise this, and shows empty-history note", async ({
  page,
  request,
}) => {
  await installSpeechStub(page);
  await page.goto("/interview/learning");
  await expect(page.locator("main h1")).toHaveText("Learning Plan");
  await expect(page.getByTestId("learning-focus-list").locator("section")).toHaveCount(3);
  await expect(page.getByText("Filler words", { exact: true })).toBeVisible();
  await expect(page.getByText("STAR structure", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Practise this", exact: true }).first().click();
  await expect(page).toHaveURL(/\/interview\/live\?session=00000000-0000-4000-8500-000000000001/);

  const calls = await getCalls(request);
  const practiceCall = calls.find(
    (c) => c.method === "POST" && c.path === "/interview/live/practice",
  );
  expect(practiceCall?.body?.question_keys).toEqual(["beh-collab-3"]);

  // Empty state shows note from server
  await setInsightsMode(request, { history: "insufficient" });
  await page.goto("/interview/learning");
  await expect(page.getByTestId("learning-empty")).toBeVisible();
  await expect(page.getByTestId("learning-note")).toContainText("at least 5 measured answers");

  await setInsightsMode(request, { history: "clean" });
  await page.reload();
  await expect(page.getByRole("heading", { name: "No recurring weak spots" })).toBeVisible();
  await expect(page.getByTestId("learning-note")).toHaveCount(0);
});

test("live coaching throttles rapid acknowledgements, clears on null, and saves the toggle", async ({
  page,
  request,
}) => {
  await installSpeechStub(page);
  const delivery = {
    words_per_minute: 148,
    pace: "good",
    filler_count: 1,
    fillers_per_100_words: 4.2,
    hint: "Steady pace — keep your sentences crisp.",
  };
  const readings = [
    delivery,
    delivery,
    { ...delivery, words_per_minute: 156 },
    null,
    { ...delivery, words_per_minute: 152 },
  ];
  const ready = readings.map(() => Promise.withResolvers<void>());
  const acknowledged = readings.map(() => Promise.withResolvers<PartialTranscript>());
  let chunkIndex = 0;

  // Queue all chunks on entering listening mode, then let the test release each ACK.
  await page.route("**/interview-live/pcm-worklet.js", (route) => route.fulfill({
    contentType: "application/javascript",
    body: `
      class FixtureCapture extends AudioWorkletProcessor {
        constructor() {
          super();
          this.port.onmessage = ({ data }) => {
            if (data.type !== "set_mode" || data.mode !== "listening" || this.sent) return;
            this.sent = true;
            for (let index = 0; index < ${readings.length}; index += 1) {
              const pcm = new ArrayBuffer(19200);
              this.port.postMessage({ type: "chunk", pcm }, [pcm]);
            }
          };
        }
        process() { return true; }
      }
      registerProcessor("pcm-capture-processor", FixtureCapture);
    `,
  }));
  const audioPath = "**/api/interview/live/sessions/*/answers/*/audio?*";
  await page.route(audioPath, async (route) => {
    const index = chunkIndex++;
    if (index >= readings.length) {
      await route.continue();
      return;
    }
    await ready[index].promise;
    await setInsightsMode(request, { liveDelivery: readings[index] });
    const response = await route.fetch();
    const partial = (await response.json()) as PartialTranscript;
    await route.fulfill({ response });
    acknowledged[index].resolve(partial);
  });

  async function acknowledge(index: number) {
    ready[index].resolve();
    const partial = await acknowledged[index].promise;
    await expect(page.getByText(new RegExp(`chunk #${partial.seq}$`))).toBeVisible();
    await page.clock.runFor(50);
    return partial;
  }

  await page.clock.install();
  await page.goto("/interview/live");
  const firstChunk = page.waitForRequest(audioPath);
  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=/);
  await firstChunk;
  await page.clock.pauseAt(await page.evaluate(() => Date.now() + 1000));

  const strip = page.getByTestId("live-coaching-strip");
  const wpm = page.getByTestId("live-coaching-wpm");
  const short = await acknowledge(0);
  expect(short.text.split(/\s+/).length).toBeLessThan(15);
  expect(short.live).toBeNull();
  await expect(strip).toHaveCount(0);

  const measured = await acknowledge(1);
  expect(measured.live?.words).toBe(measured.text.split(/\s+/).length);
  await expect(wpm).toHaveText("148 WPM");
  await expect(page.getByTestId("live-coaching-pace")).toHaveText("Steady");
  await expect(page.getByTestId("live-coaching-fillers")).toHaveText("1 filler (4.2 / 100w)");
  await expect(page.getByTestId("live-coaching-hint")).toContainText("Steady pace");

  const pending = await acknowledge(2);
  expect(pending.live?.words_per_minute).toBe(156);
  expect(await wpm.allTextContents()).toEqual(["148 WPM"]);
  const cleared = await acknowledge(3);
  expect(cleared.answer_id).toBe(measured.answer_id);
  expect(cleared.live).toBeNull();
  expect(await strip.count()).toBe(0);
  const resumed = await acknowledge(4);
  expect(resumed.answer_id).toBe(measured.answer_id);
  expect(resumed.live?.words_per_minute).toBe(152);
  expect(await strip.count()).toBe(0);
  await page.clock.runFor(1000);
  await expect(wpm).toHaveText("152 WPM");
  await page.clock.resume();

  // Toggle off hides it and persists across reload
  const toggle = page.getByRole("checkbox", { name: "Live coaching" });
  await toggle.uncheck();
  await expect(page.getByTestId("live-coaching-strip")).toHaveCount(0);

  const saved = await page.evaluate(() =>
    window.localStorage.getItem("jobrunner:interview-live:coaching-strip-enabled"),
  );
  expect(saved).toBe("0");

  await page.reload();
  await expect(page.getByRole("checkbox", { name: "Live coaching" })).not.toBeChecked();
  await expect(page.getByTestId("live-coaching-strip")).toHaveCount(0);
});
