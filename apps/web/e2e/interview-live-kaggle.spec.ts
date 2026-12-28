import path from "node:path";
import { test as base, expect, type APIRequestContext, type Page } from "./silent";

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

async function installSpeechStub(page: Page, speakDurationMs = 50) {
  await page.addInitScript((durationMs: number) => {
    const localVoice = {
      voiceURI: "com.apple.voice.local.Samantha",
      name: "Samantha (Local)",
      lang: "en-US",
      localService: true,
      default: true,
    };
    const timers: number[] = [];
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
          }, durationMs),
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
  }, speakDurationMs);
}

async function getCalls(request: APIRequestContext) {
  const res = await request.get(`${apiOrigin}/__calls`);
  expect(res.ok()).toBeTruthy();
  return (await res.json()) as {
    method: string;
    path: string;
    query: string;
    body: Record<string, unknown> | null;
  }[];
}

async function completeTypedInterview(
  page: Page,
  request: APIRequestContext,
  answers: readonly string[],
) {
  await installSpeechStub(page);
  await page.goto("/interview/live");
  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=([^&]+)/);
  const sessionId = new URL(page.url()).searchParams.get("session")!;

  await expect(page.getByText("Listening", { exact: true }).first()).toBeVisible();
  await page.getByRole("button", { name: "Type instead" }).click();

  for (const text of answers) {
    await expect(page.getByLabel("Type your answer")).toBeEnabled();
    await page.getByLabel("Type your answer").fill(text);
    await page.getByRole("button", { name: "Submit answer" }).click();
    await expect(page.getByText(text)).toBeVisible();
  }

  await page.getByRole("button", { name: "End interview", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Interview report" })).toBeVisible();

  const sessionRes = await request.get(`${apiOrigin}/interview/live/sessions/${sessionId}`);
  const sessionData = (await sessionRes.json()) as {
    turns: { seq: number; answer_id?: string; text: string }[];
  };
  const candidateTurns = sessionData.turns.filter((t) => Boolean(t.answer_id));
  return { sessionId, candidateTurns };
}

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("setup checkbox covers posting questions only, shows readiness disclosure, and labels posting questions", async ({
  page,
  request,
}) => {
  expect((await request.post(`${apiOrigin}/__table-fixtures`)).ok()).toBeTruthy();
  await installSpeechStub(page);
  await page.goto("/interview/live");

  // While it streams in, the page also holds a copy outside <main>, so a bare
  // getByText is a strict-mode race (wave 6 run, 2026-12-22).
  const main = page.getByRole("main");
  await expect(main.getByText("Local engine ready", { exact: true })).toBeVisible();
  await expect(
    main.getByText(/Answers are never sent during the interview; follow-ups stay on this machine/i),
  ).toBeVisible();

  await page.getByRole("button", { name: "Review remote AI disclosure" }).click();
  const disclosure = page.locator("#remote-ai-disclosure");
  await expect(disclosure).toBeVisible();
  await expect(disclosure).toContainText(/job posting's title and description/i);
  await expect(disclosure).toContainText(/Your answers during the interview/i);

  await main.getByLabel("Application (optional)").selectOption("synthetic-application");
  await page.getByRole("checkbox", { name: /Enable remote AI \(Kaggle\)/i }).check();

  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=/);
  await expect(page.getByText("From the posting", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/reliable distributed pipelines/i).first()).toBeVisible();
  await expect(page.getByText(/Remote AI \(Kaggle\) enabled/i)).toHaveCount(0);
});

test("report review sends exact preview revisions, displays redacted text as is, and excludes unticked answers", async ({
  page,
  request,
}) => {
  const answer1Raw =
    "I profiled slow joins with KeepAlphaTelemetry and emailed review53canary@example.org.";
  const answer1Redacted =
    "I profiled slow joins with KeepAlphaTelemetry and emailed [EMAIL].";
  const answer2Text =
    "I weighed cache invalidation trade-offs with UntickedDistinctiveKestrel metrics.";
  const answer3Text =
    "My target salary expectation is around 180000 with PayFlaggedQuartz details.";

  const { sessionId, candidateTurns } = await completeTypedInterview(page, request, [
    answer1Raw,
    answer2Text,
    answer3Text,
  ]);
  expect(candidateTurns).toHaveLength(3);
  const [ans1Id, ans2Id, ans3Id] = candidateTurns.map((t) => t.answer_id!);

  // Fetch expected revision from the mock preview endpoint.
  const previewRes = await request.get(
    `${apiOrigin}/interview/live/sessions/${sessionId}/review/preview`,
  );
  const previewData = (await previewRes.json()) as {
    items: { answer_id: string; revision: string }[];
  };
  const ans1Revision = previewData.items.find((i) => i.answer_id === ans1Id)!.revision;
  expect(ans1Revision.length).toBeGreaterThan(0);

  // Open per-answer preview in the UI.
  await page.getByRole("button", { name: "Review with Kaggle", exact: true }).click();

  const reviewDisclosure = page.locator("#kaggle-review-disclosure");
  await expect(reviewDisclosure).toBeVisible();
  await expect(reviewDisclosure).toContainText("only the answers you tick, exactly as shown");
  await expect(reviewDisclosure).toContainText("answers you leave unticked");

  const item1 = page.getByTestId(`review-preview-item-${ans1Id}`);
  const item2 = page.getByTestId(`review-preview-item-${ans2Id}`);
  const item3 = page.getByTestId(`review-preview-item-${ans3Id}`);

  // Preview shows the redacted outbound text as is (not the raw email).
  await expect(item1).toContainText(answer1Redacted);
  await expect(item1).not.toContainText("review53canary@example.org");
  await expect(item1.getByRole("checkbox")).toBeChecked();

  await expect(item2).toContainText("question stays on this Mac");
  await expect(item2).toContainText(answer2Text);
  await expect(item2.getByRole("checkbox")).toBeChecked();

  await expect(item3).toContainText(answer3Text);
  await expect(item3).toContainText("looks like it mentions pay");
  await expect(item3.getByRole("checkbox")).not.toBeChecked();

  // Zero POST /review calls before clicking send.
  const callsBeforeSend = await getCalls(request);
  expect(
    callsBeforeSend.filter(
      (c) => c.method === "POST" && c.path === `/interview/live/sessions/${sessionId}/review`,
    ),
  ).toHaveLength(0);

  await item2.getByRole("checkbox").uncheck();
  await item1.getByRole("checkbox").uncheck();
  await expect(page.getByRole("button", { name: "Send 0 answers to Kaggle" })).toBeDisabled();

  await item1.getByRole("checkbox").check();
  expect(
    (await request.post(`${apiOrigin}/__live-review-mode`, { data: { delayMs: 200 } })).ok(),
  ).toBeTruthy();

  await page.getByRole("button", { name: "Send 1 answer to Kaggle" }).click();
  await expect(page.getByText(/Sending selected answers to your Kaggle notebook/i)).toBeVisible();

  await expect(item1.getByText("Done", { exact: true })).toBeVisible();
  await expect(item1.getByRole("checkbox")).toBeDisabled();
  await expect(item1.getByRole("checkbox")).not.toBeChecked();

  await expect(page.getByText("Includes remote AI notes (Kaggle)", { exact: true })).toBeVisible();
  await expect(page.getByText("Remote AI", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "How to structure it" })).toHaveCount(1);

  const callsAfterSend = await getCalls(request);
  const reviewCalls = callsAfterSend.filter(
    (c) => c.method === "POST" && c.path === `/interview/live/sessions/${sessionId}/review`,
  );
  expect(reviewCalls).toHaveLength(1);
  expect(reviewCalls[0]?.body).toEqual({
    consent: true,
    answers: [{ answer_id: ans1Id, revision: ans1Revision }],
  });
  const serialized = JSON.stringify(reviewCalls[0]?.body ?? {});
  expect(serialized).not.toContain(ans2Id);
  expect(serialized).not.toContain(ans3Id);
  expect(serialized).not.toContain("UntickedDistinctiveKestrel");
  expect(serialized).not.toContain("PayFlaggedQuartz");
});

test("no_admissible_notes skip leaves answer selectable and allows retry", async ({
  page,
  request,
}) => {
  const { candidateTurns } = await completeTypedInterview(page, request, [
    "I added structured retries and circuit breakers around downstream webhooks.",
  ]);
  const ans1Id = candidateTurns[0].answer_id!;

  expect(
    (
      await request.post(`${apiOrigin}/__live-review-mode`, {
        data: { noAdmissibleNotesAll: true },
      })
    ).ok(),
  ).toBeTruthy();

  await page.getByRole("button", { name: "Review with Kaggle", exact: true }).click();
  const item1 = page.getByTestId(`review-preview-item-${ans1Id}`);
  await expect(item1.getByRole("checkbox")).toBeChecked();

  await page.getByRole("button", { name: "Send 1 answer to Kaggle" }).click();

  await expect(item1).toContainText("Kaggle returned nothing usable for this answer");
  await expect(page.getByText("No answers were reviewed.", { exact: true })).toBeVisible();
  await expect(item1.getByText("Done", { exact: true })).toHaveCount(0);
  await expect(item1.getByRole("checkbox")).toBeEnabled();
  await expect(page.getByText("Local analysis only", { exact: true })).toBeVisible();

  // Retrying once Kaggle returns usable notes marks the answer Done.
  expect(
    (
      await request.post(`${apiOrigin}/__live-review-mode`, {
        data: { noAdmissibleNotesAll: false },
      })
    ).ok(),
  ).toBeTruthy();
  await page.getByRole("button", { name: "Send 1 answer to Kaggle" }).click();
  await expect(item1.getByText("Done", { exact: true })).toBeVisible();
  await expect(item1.getByRole("checkbox")).toBeDisabled();
});

test("invalid_state on stale revision reloads preview and prompts owner to check again", async ({
  page,
  request,
  runtimeErrors,
}) => {
  const { sessionId, candidateTurns } = await completeTypedInterview(page, request, [
    "I verified rollback safety with SafePreviewCanary checks.",
  ]);
  const turn = candidateTurns[0];
  const ans1Id = turn.answer_id!;

  await page.getByRole("button", { name: "Review with Kaggle", exact: true }).click();
  const item1 = page.getByTestId(`review-preview-item-${ans1Id}`);
  await expect(item1).toContainText("SafePreviewCanary");
  await expect(item1.getByRole("checkbox")).toBeChecked();

  // Simulate another tab editing the answer after the preview was opened.
  const patchRes = await request.patch(
    `${apiOrigin}/interview/live/sessions/${sessionId}/turns/${turn.seq}`,
    {
      data: { text: "I need visa sponsorship. UnseenStaleApprovalCanary." },
    },
  );
  expect(patchRes.ok()).toBeTruthy();

  await page.getByRole("button", { name: "Send 1 answer to Kaggle" }).click();

  await expect(page.locator("main").getByRole("alert")).toContainText(
    "An answer changed since you looked; please check again.",
  );
  // Preview reloaded automatically with the edited text and pre-unticked flag.
  await expect(item1).toContainText("UnseenStaleApprovalCanary");
  await expect(item1).toContainText("work authorization");
  await expect(item1.getByRole("checkbox")).not.toBeChecked();
  await expect(page.getByText("Local analysis only", { exact: true })).toBeVisible();

  for (let i = runtimeErrors.length - 1; i >= 0; i -= 1) {
    if (/Failed to load resource: the server responded with a status of 409/.test(runtimeErrors[i])) {
      runtimeErrors.splice(i, 1);
    }
  }
});

test("stale reload keeps unticked answer B unticked and unticks edited unflagged answer A", async ({
  page,
  request,
  runtimeErrors,
}) => {
  const { sessionId, candidateTurns } = await completeTypedInterview(page, request, [
    "Answer A original unflagged latency debugging note.",
    "Answer B private local note KeepUntickedAfterReload.",
  ]);
  const [turnA, turnB] = candidateTurns;
  const ansAId = turnA.answer_id!;
  const ansBId = turnB.answer_id!;

  await page.getByRole("button", { name: "Review with Kaggle", exact: true }).click();
  const itemA = page.getByTestId(`review-preview-item-${ansAId}`);
  const itemB = page.getByTestId(`review-preview-item-${ansBId}`);
  await expect(itemA.getByRole("checkbox")).toBeChecked();
  await expect(itemB.getByRole("checkbox")).toBeChecked();

  // Owner explicitly unticks B.
  await itemB.getByRole("checkbox").uncheck();
  await expect(page.getByRole("button", { name: "Send 1 answer to Kaggle" })).toBeEnabled();

  // Edit A elsewhere to a new, still-unflagged text.
  const patchRes = await request.patch(
    `${apiOrigin}/interview/live/sessions/${sessionId}/turns/${turnA.seq}`,
    {
      data: { text: "Answer A revised unflagged indexing benchmark note." },
    },
  );
  expect(patchRes.ok()).toBeTruthy();

  await page.getByRole("button", { name: "Send 1 answer to Kaggle" }).click();
  await expect(page.locator("main").getByRole("alert")).toContainText(
    "An answer changed since you looked; please check again.",
  );

  // After reload: B stays unticked, and changed unflagged A is unticked requiring a fresh tick.
  await expect(itemA).toContainText("Answer A revised unflagged indexing benchmark note.");
  await expect(itemA.getByRole("checkbox")).not.toBeChecked();
  await expect(itemB.getByRole("checkbox")).not.toBeChecked();
  await expect(page.getByRole("button", { name: "Send 0 answers to Kaggle" })).toBeDisabled();

  // Freshly tick only A and submit; second POST must contain only A and never B.
  await itemA.getByRole("checkbox").check();
  await page.getByRole("button", { name: "Send 1 answer to Kaggle" }).click();
  await expect(itemA.getByText("Done", { exact: true })).toBeVisible();
  await expect(itemB.getByRole("checkbox")).not.toBeChecked();

  const calls = await getCalls(request);
  const reviewCalls = calls.filter(
    (c) => c.method === "POST" && c.path === `/interview/live/sessions/${sessionId}/review`,
  );
  expect(reviewCalls).toHaveLength(2);
  const secondBody = reviewCalls[1]?.body as {
    consent: boolean;
    answers: { answer_id: string; revision: string }[];
  };
  expect(secondBody.consent).toBe(true);
  expect(secondBody.answers.map((a) => a.answer_id)).toEqual([ansAId]);
  expect(JSON.stringify(secondBody)).not.toContain(ansBId);

  for (let i = runtimeErrors.length - 1; i >= 0; i -= 1) {
    if (/Failed to load resource: the server responded with a status of 409/.test(runtimeErrors[i])) {
      runtimeErrors.splice(i, 1);
    }
  }
});

test("report review shows plain error when Kaggle notebook is unreachable and keeps report local", async ({
  page,
  request,
  runtimeErrors,
}) => {
  await completeTypedInterview(page, request, [
    "I rolled out staged migrations with automated verification checks.",
  ]);

  expect(
    (await request.post(`${apiOrigin}/__live-review-mode`, { data: { unreachable: true } })).ok(),
  ).toBeTruthy();

  await page.getByRole("button", { name: "Review with Kaggle", exact: true }).click();
  await expect(page.locator("#kaggle-review-disclosure")).toBeVisible();
  const sendBtn = page.getByRole("button", { name: "Send 1 answer to Kaggle", exact: true });
  await expect(sendBtn).toBeEnabled();
  await sendBtn.click();

  await expect(page.locator("main").getByRole("alert")).toContainText(
    "Kaggle notebook is unreachable; nothing was saved.",
  );
  await expect(page.getByText("Local analysis only", { exact: true })).toBeVisible();
  await expect(sendBtn).toBeEnabled();

  for (let i = runtimeErrors.length - 1; i >= 0; i -= 1) {
    if (/Failed to load resource: the server responded with a status of 500/.test(runtimeErrors[i])) {
      runtimeErrors.splice(i, 1);
    }
  }
});
