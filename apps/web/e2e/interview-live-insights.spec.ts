import path from "node:path";
import { test as base, expect, type APIRequestContext, type Page } from "@playwright/test";

const WAV_FIXTURE = path.resolve(__dirname, "fixtures/answer-sample.wav");
const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

base.use({
  launchOptions: {
    args: [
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
  await setInsightsMode(request, { emptyAnalytics: true });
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
  await page.getByRole("button", { name: "Practise these", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=00000000-0000-4000-8500-000000000001/);

  const calls = await getCalls(request);
  const practiceCall = calls.find(
    (c) => c.method === "POST" && c.path === "/interview/live/practice",
  );
  expect(practiceCall?.body?.question_keys).toEqual(["tech-memory-16"]);

  // Chosen bank question is shown on the live screen
  await expect(page.getByText(/steady memory leak/i).first()).toBeVisible();

  // Empty state
  await setInsightsMode(request, { emptyQuestions: true });
  await page.goto("/interview/questions");
  await expect(page.getByTestId("questions-empty")).toBeVisible();
});

test("learning plan renders focus cards, launches Practise this, and shows empty-history note", async ({
  page,
  request,
}) => {
  await installSpeechStub(page);
  await page.goto("/interview/learning");
  await expect(page.locator("main h1")).toHaveText("Learning Plan");
  await expect(page.getByTestId("learning-focus-list").locator("section")).toHaveCount(2);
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
  await setInsightsMode(request, { emptyLearning: true });
  await page.goto("/interview/learning");
  await expect(page.getByTestId("learning-empty")).toBeVisible();
  await expect(page.getByTestId("learning-note")).toContainText("at least 5 measured answers");
});

test("live coaching strip hides when null, shows PartialTranscript.live, and persists toggle in localStorage", async ({
  page,
  request,
}) => {
  await installSpeechStub(page);

  // Start with live = null (default): strip stays hidden even while chunks upload
  await page.goto("/interview/live");
  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=/);
  await expect
    .poll(
      async () =>
        (await getCalls(request)).filter((c) => c.method === "PUT" && c.path.endsWith("/audio"))
          .length,
      { timeout: 15_000 },
    )
    .toBeGreaterThan(0);
  await expect(page.getByTestId("live-coaching-strip")).toHaveCount(0);

  // Now return a non-null LiveDelivery reading on subsequent audio chunks
  await setInsightsMode(request, {
    liveDelivery: {
      words: 24,
      words_per_minute: 148,
      pace: "good",
      filler_count: 1,
      fillers_per_100_words: 4.2,
      hint: "Steady pace — keep your sentences crisp.",
    },
  });

  await expect(page.getByTestId("live-coaching-strip")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("live-coaching-wpm")).toHaveText("148 WPM");
  await expect(page.getByTestId("live-coaching-pace")).toHaveText("Steady");
  await expect(page.getByTestId("live-coaching-fillers")).toHaveText("1 filler (4.2 / 100w)");
  await expect(page.getByTestId("live-coaching-hint")).toContainText("Steady pace");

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
