import path from "node:path";
import { test as base, expect, type Page } from "@playwright/test";

const WAV_FIXTURE = path.resolve(__dirname, "fixtures/answer-sample.wav");
const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

// Launch Chromium with fake media UI and our synthetic 16 kHz WAV fixture.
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

/**
 * Stub window.speechSynthesis with one local voice and one remote voice so
 * tests verify local-only voice filtering, spoken question calls, and cancel.
 */
async function installSpeechStub(page: Page, options?: { speakDurationMs?: number }) {
  const speakDurationMs = options?.speakDurationMs ?? 80;
  await page.addInitScript((durationMs: number) => {
    const localVoice = {
      voiceURI: "com.apple.voice.local.Samantha",
      name: "Samantha (Local)",
      lang: "en-US",
      localService: true,
      default: true,
    };
    const remoteVoice = {
      voiceURI: "com.cloud.voice.Remote",
      name: "Cloud Remote Voice",
      lang: "en-US",
      localService: false,
      default: false,
    };
    const state = {
      spoken: [] as { text: string; voiceURI: string | null; localService: boolean | null; rate: number }[],
      cancelCount: 0,
      timers: [] as number[],
    };
    (window as unknown as Record<string, unknown>).__speechStub = state;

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
      addEventListener() {
        // Voices are already loaded immediately in the stub.
      },
      removeEventListener() {},
      getVoices() {
        return [remoteVoice, localVoice];
      },
      cancel() {
        state.cancelCount += 1;
        this.speaking = false;
        while (state.timers.length > 0) {
          window.clearTimeout(state.timers.pop());
        }
      },
      speak(utterance: FakeUtterance) {
        this.speaking = true;
        state.spoken.push({
          text: utterance.text,
          voiceURI: utterance.voice?.voiceURI ?? null,
          localService: utterance.voice ? Boolean(utterance.voice.localService) : null,
          rate: utterance.rate,
        });
        utterance.onstart?.({});
        const timer = window.setTimeout(() => {
          this.speaking = false;
          utterance.onend?.({});
        }, durationMs);
        state.timers.push(timer);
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

async function getCalls(request: import("@playwright/test").APIRequestContext) {
  const res = await request.get(`${apiOrigin}/__calls`);
  expect(res.ok()).toBeTruthy();
  return (await res.json()) as {
    method: string;
    path: string;
    query: string;
    body: Record<string, unknown> | null;
  }[];
}

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("setup screen loads readiness, filters local voices, and gates remote AI on disclosure", async ({
  page,
}) => {
  await installSpeechStub(page);
  await page.goto("/");
  await page.getByRole("link", { name: "Interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live$/);
  await expect(page.locator("main h1")).toHaveText("Live Interview");

  // Readiness from GET /interview/live/readiness
  await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();
  await expect(page.getByText("base.en · loaded")).toBeVisible();

  // Only localService === true voices are listed; remote voices are excluded
  const voiceSelect = page.getByLabel("Interviewer voice (local system voices only)");
  await expect(voiceSelect.locator("option")).toHaveCount(1);
  await expect(voiceSelect.locator("option").first()).toContainText("Samantha (Local)");

  // Camera preview is off by default and states Wave 1 local-only boundary
  const cameraToggle = page.getByLabel("Show local camera preview (off by default)");
  await expect(cameraToggle).not.toBeChecked();
  await expect(page.getByText(/never uploaded, stored, or analysed in Wave 1/i)).toBeVisible();

  // Remote AI checkbox is disabled until disclosure is opened
  const remoteCheckbox = page.getByRole("checkbox", {
    name: /Enable remote AI \(Kaggle\)/i,
  });
  await expect(remoteCheckbox).toBeDisabled();
  await expect(remoteCheckbox).not.toBeChecked();

  await page.getByRole("button", { name: "Review remote AI disclosure" }).click();
  await expect(page.getByText("Sends", { exact: true })).toBeVisible();
  await expect(page.getByText("Never sends", { exact: true })).toBeVisible();
  await expect(page.getByText(/Raw microphone audio or camera video/i)).toBeVisible();
  await expect(remoteCheckbox).toBeEnabled();
});

test("spoken interview loop speaks question, posts PCM chunks, finalizes, advances, corrects, and reports", async ({
  page,
  request,
}) => {
  await installSpeechStub(page, { speakDurationMs: 80 });
  await page.goto("/interview/live");
  await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=/);

  // First question arrives and is spoken with a local-only voice
  await expect(
    page.getByText("Tell me about a production bug you diagnosed and how you verified the fix.").first(),
  ).toBeVisible();

  await expect
    .poll(async () => {
      return await page.evaluate(() => {
        const stub = (window as unknown as { __speechStub?: { spoken: { text: string; localService: boolean }[] } }).__speechStub;
        return stub?.spoken ?? [];
      });
    })
    .toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          text: "Tell me about a production bug you diagnosed and how you verified the fix.",
          localService: true,
        }),
      ]),
    );

  // AudioWorklet streams 16 kHz s16le PCM chunks to PUT .../audio
  await expect
    .poll(
      async () => {
        const calls = await getCalls(request);
        return calls.filter(
          (call) =>
            call.method === "PUT" &&
            /^\/interview\/live\/sessions\/[^/]+\/answers\/[^/]+\/audio$/.test(call.path) &&
            typeof call.body?.byteLength === "number" &&
            call.body.byteLength > 0,
        ).length;
      },
      { timeout: 15_000 },
    )
    .toBeGreaterThan(0);

  // Auto-VAD silence detection (or end of answer) finalizes and fetches the next question
  await expect(
    page.getByText("Walk me through a technical trade-off you made under a tight deadline.").first(),
  ).toBeVisible({ timeout: 15_000 });

  const callsAfterQ1 = await getCalls(request);
  expect(
    callsAfterQ1.some(
      (call) =>
        call.method === "POST" &&
        /^\/interview\/live\/sessions\/[^/]+\/answers\/[^/]+\/finalize$/.test(call.path),
    ),
  ).toBeTruthy();

  // Correct the first candidate transcript inline
  await page.getByRole("button", { name: "Correct transcript", exact: true }).first().click();
  const correctionBox = page.getByLabel(/Edit transcript/i);
  await correctionBox.fill("I led the Postgres migration and cut p95 latency by 40%.");
  await page.getByRole("button", { name: "Save correction", exact: true }).click();
  await expect(page.getByText("Corrected", { exact: true })).toBeVisible();

  // End interview and verify the report view
  await page.getByRole("button", { name: "End interview", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Interview report" })).toBeVisible();
  await expect(page.getByText("Measured delivery totals")).toBeVisible();
  await expect(page.getByText("What to practise next")).toBeVisible();
  await expect(
    page.getByText("I led the Postgres migration and cut p95 latency by 40%."),
  ).toBeVisible();
});

test("type instead of speaking submits typed answer and advances", async ({ page, request }) => {
  await installSpeechStub(page, { speakDurationMs: 60 });
  await page.goto("/interview/live");
  await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(
    page.getByText("Tell me about a production bug you diagnosed and how you verified the fix.").first(),
  ).toBeVisible();

  await page.getByRole("button", { name: "Type instead", exact: true }).click();
  const textarea = page.getByLabel("Type your answer");
  await expect(textarea).toBeEnabled();
  await textarea.fill("I reproduced the lock contention locally and added an index verified by load tests.");
  await page.getByRole("button", { name: "Submit answer", exact: true }).click();

  await expect(
    page.getByText("Walk me through a technical trade-off you made under a tight deadline.").first(),
  ).toBeVisible();

  const calls = await getCalls(request);
  const finalizeCall = calls.find(
    (call) =>
      call.method === "POST" &&
      /^\/interview\/live\/sessions\/[^/]+\/answers\/[^/]+\/finalize$/.test(call.path),
  );
  expect(finalizeCall?.body).toMatchObject({
    question_seq: 0,
    text: "I reproduced the lock contention locally and added an index verified by load tests.",
  });
});

test("pause and resume transitions state and calls API pause and resume", async ({
  page,
  request,
}) => {
  await installSpeechStub(page, { speakDurationMs: 60 });
  await page.goto("/interview/live");
  await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(
    page.getByText("Tell me about a production bug you diagnosed and how you verified the fix.").first(),
  ).toBeVisible();

  // Switch to typed mode so auto-VAD doesn't race while checking paused UI
  await page.getByRole("button", { name: "Type instead", exact: true }).click();
  await page.getByRole("button", { name: "Pause", exact: true }).click();
  await expect(page.getByRole("button", { name: "Resume interview", exact: true })).toBeVisible();
  await expect(page.getByText("Paused", { exact: true }).first()).toBeVisible();

  await page.getByRole("button", { name: "Resume interview", exact: true }).click();
  await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeVisible();
  await expect(page.getByLabel("Type your answer")).toBeEnabled();

  const calls = await getCalls(request);
  expect(calls.some((c) => c.method === "POST" && c.path.endsWith("/pause"))).toBeTruthy();
  expect(calls.some((c) => c.method === "POST" && c.path.endsWith("/resume"))).toBeTruthy();
});

test("refresh mid-answer recovers checkpoint, finalizes open audio, and continues", async ({
  page,
  request,
}) => {
  await installSpeechStub(page, { speakDurationMs: 60 });
  await page.goto("/interview/live");
  await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=/);

  // Switch to push-to-talk so we deterministically upload a chunk and hold the answer open
  await page.getByRole("button", { name: /Push-to-talk:/i }).click();
  await expect(page.getByRole("button", { name: /Hold to speak/i })).toBeEnabled();

  const pttButton = page.getByRole("button", { name: /Hold to speak/i });
  await pttButton.dispatchEvent("pointerdown", { pointerId: 1, button: 0 });

  // Wait until at least one PCM chunk has uploaded AND debounced checkpoint saved open_answer_id
  await expect
    .poll(
      async () => {
        const calls = await getCalls(request);
        const hasAudio = calls.some(
          (c) =>
            c.method === "PUT" &&
            /^\/interview\/live\/sessions\/[^/]+\/answers\/[^/]+\/audio$/.test(c.path),
        );
        const hasCheckpoint = calls.some(
          (c) =>
            c.method === "PUT" &&
            c.path.endsWith("/checkpoint") &&
            c.body?.phase === "LISTENING" &&
            typeof c.body?.open_answer_id === "string",
        );
        return hasAudio && hasCheckpoint;
      },
      { timeout: 15_000 },
    )
    .toBe(true);

  const callsBeforeReload = await getCalls(request);
  expect(
    callsBeforeReload.some(
      (c) =>
        c.method === "POST" &&
        /^\/interview\/live\/sessions\/[^/]+\/answers\/[^/]+\/finalize$/.test(c.path),
    ),
  ).toBe(false);

  // Reload the page mid-answer
  await page.reload();

  // Recovery fetches GET /sessions/{id}, finalizes the open answer, and moves to question 2
  await expect(
    page.getByText("Walk me through a technical trade-off you made under a tight deadline.").first(),
  ).toBeVisible({ timeout: 15_000 });

  const callsAfterReload = await getCalls(request);
  expect(
    callsAfterReload.some(
      (c) =>
        c.method === "GET" &&
        /^\/interview\/live\/sessions\/[^/]+$/.test(c.path),
    ),
  ).toBe(true);
  expect(
    callsAfterReload.some(
      (c) =>
        c.method === "POST" &&
        /^\/interview\/live\/sessions\/[^/]+\/answers\/[^/]+\/finalize$/.test(c.path),
    ),
  ).toBe(true);
});

test("microphone permission denied offers type instead and lets the session continue", async ({
  page,
}) => {
  await installSpeechStub(page, { speakDurationMs: 60 });
  await page.addInitScript(() => {
    const mediaDevices = navigator.mediaDevices ?? ({} as MediaDevices);
    Object.defineProperty(mediaDevices, "getUserMedia", {
      configurable: true,
      value: () => Promise.reject(new DOMException("Permission denied", "NotAllowedError")),
    });
  });

  await page.goto("/interview/live");
  await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: /Microphone permission was denied/i }).first(),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Type instead", exact: true }).first()).toBeVisible();

  const textarea = page.getByLabel("Type your answer");
  await expect(textarea).toBeEnabled();
  await textarea.fill("Typing my answer because microphone access was denied.");
  await page.getByRole("button", { name: "Submit answer", exact: true }).click();

  await expect(
    page.getByText("Walk me through a technical trade-off you made under a tight deadline.").first(),
  ).toBeVisible();
});

test("history lists saved sessions, opens a report, and deletes a session", async ({
  page,
  request,
}) => {
  await installSpeechStub(page, { speakDurationMs: 60 });

  // Create and finish two sessions via the mock API so history has real rows
  const s1Res = await request.post(`${apiOrigin}/interview/live/sessions`, {
    data: {
      interview_type: "behavioral",
      difficulty: "adaptive",
      duration_minutes: 30,
      interviewer: "neutral",
      mode: "mock",
      feedback: "minimal",
      application_id: null,
      plan_id: null,
      resume_id: null,
      remote_ai: false,
    },
  });
  const s1 = (await s1Res.json()) as { id: string };
  await request.post(`${apiOrigin}/interview/live/sessions/${s1.id}/start`);
  await request.post(`${apiOrigin}/interview/live/sessions/${s1.id}/next`);
  await request.post(`${apiOrigin}/interview/live/sessions/${s1.id}/finish`);

  const s2Res = await request.post(`${apiOrigin}/interview/live/sessions`, {
    data: {
      interview_type: "system_design",
      difficulty: "hard",
      duration_minutes: 45,
      interviewer: "challenging",
      mode: "guided",
      feedback: "detailed",
      application_id: null,
      plan_id: null,
      resume_id: null,
      remote_ai: false,
    },
  });
  const s2 = (await s2Res.json()) as { id: string };
  await request.post(`${apiOrigin}/interview/live/sessions/${s2.id}/start`);
  await request.post(`${apiOrigin}/interview/live/sessions/${s2.id}/finish`);

  await page.goto("/interview/history");
  await expect(page.locator("main h1")).toHaveText("Interview History");
  await expect(page.getByRole("heading", { name: "Behavioral" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "System design" })).toBeVisible();

  // Open one completed session's report
  await page.getByRole("link", { name: "View report", exact: true }).first().click();
  await expect(page).toHaveURL(new RegExp(`/interview/live\\?session=${s2.id}`));
  await expect(page.getByRole("heading", { name: "Interview report" })).toBeVisible();

  // Return to history and delete the System design session
  await page.getByRole("link", { name: "Past sessions", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/history$/);

  await page.getByRole("button", { name: "Delete System design session", exact: true }).click();
  await page.getByRole("button", { name: "Confirm delete", exact: true }).click();
  await expect(page.getByRole("heading", { name: "System design" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Behavioral" })).toBeVisible();

  const calls = await getCalls(request);
  expect(
    calls.some(
      (c) =>
        c.method === "DELETE" &&
        c.path === `/interview/live/sessions/${s2.id}`,
    ),
  ).toBe(true);
});

test("409 invalid_state on audio PUT stops sending chunks without retrying or showing offline", async ({
  page,
  request,
  runtimeErrors,
}) => {
  await installSpeechStub(page, { speakDurationMs: 60 });
  await page.goto("/interview/live");
  await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=/);

  // Use push-to-talk so chunks keep streaming until we trigger server-side closure.
  await page.getByRole("button", { name: /Push-to-talk:/i }).click();
  const pttButton = page.getByRole("button", { name: /Hold to speak/i });
  await expect(pttButton).toBeEnabled();
  await pttButton.dispatchEvent("pointerdown", { pointerId: 1, button: 0 });

  // Wait for chunk seq=0 to arrive and extract sessionId + answerId.
  let audioPath = "";
  await expect
    .poll(
      async () => {
        const calls = await getCalls(request);
        const match = calls.find(
          (c) =>
            c.method === "PUT" &&
            /^\/interview\/live\/sessions\/[^/]+\/answers\/[^/]+\/audio$/.test(c.path),
        );
        if (match) audioPath = match.path;
        return Boolean(match);
      },
      { timeout: 15_000 },
    )
    .toBe(true);

  // Close the answer on the server (as if already discarded/finalized elsewhere),
  // so the next audio chunk receives 409 invalid_state.
  const delRes = await request.delete(`${apiOrigin}${audioPath}`);
  expect(delRes.status()).toBe(204);

  // Client receives 409, stops sending chunks for this answer, and keeps connection Online.
  await expect(
    page.getByText("Audio stream closed for this answer — finish or retake to continue"),
  ).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("Online", { exact: true })).toBeVisible();
  await expect(page.getByText(/Offline|Reconnecting/i)).toHaveCount(0);

  const countImmediatelyAfter409 = (await getCalls(request)).filter(
    (c) => c.method === "PUT" && c.path === audioPath,
  ).length;

  // Wait past multiple chunk intervals (0.6s) and retry backoffs to prove no further chunks or retries.
  await page.waitForTimeout(1_600);

  const audioCallsFinal = (await getCalls(request)).filter(
    (c) => c.method === "PUT" && c.path === audioPath,
  );
  expect(audioCallsFinal.length).toBe(countImmediatelyAfter409);

  // Every seq sent for that answer is unique (zero retries of the 409'd chunk).
  const seqQueries = audioCallsFinal.map((c) => c.query);
  expect(new Set(seqQueries).size).toBe(seqQueries.length);
  await expect(page.getByText("Online", { exact: true })).toBeVisible();
  await expect(page.getByText(/Offline|Reconnecting/i)).toHaveCount(0);

  // Retaking resets to a fresh answerId and re-enables speaking.
  await page.getByRole("button", { name: "Retake answer", exact: true }).click();
  await expect(page.getByRole("button", { name: /Hold to speak/i })).toBeEnabled();

  // Account for Chromium's native network error log for the intentional HTTP 409 only.
  for (let i = runtimeErrors.length - 1; i >= 0; i -= 1) {
    if (/Failed to load resource: the server responded with a status of 409/.test(runtimeErrors[i])) {
      runtimeErrors.splice(i, 1);
    }
  }
});

test("setup checkbox covers posting questions only, shows readiness disclosure, and labels posting questions", async ({
  page,
  request,
}) => {
  expect((await request.post(`${apiOrigin}/__table-fixtures`)).ok()).toBeTruthy();
  await installSpeechStub(page, { speakDurationMs: 60 });
  await page.goto("/interview/live");

  await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();
  await expect(
    page.getByText(/Answers are never sent during the interview; follow-ups stay on this machine/i),
  ).toBeVisible();

  await page.getByRole("button", { name: "Review remote AI disclosure" }).click();
  const disclosure = page.locator("#remote-ai-disclosure");
  await expect(disclosure).toBeVisible();
  await expect(disclosure).toContainText(/job posting's title and description/i);
  await expect(disclosure).toContainText(/Your answers during the interview/i);

  // Choose an application, tick remote AI for posting questions only, and start.
  await page.getByLabel("Application (optional)").selectOption("synthetic-application");
  const remoteCheckbox = page.getByRole("checkbox", { name: /Enable remote AI \(Kaggle\)/i });
  await remoteCheckbox.check();

  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=/);
  await expect(page.getByText("From the posting", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/reliable distributed pipelines/i).first()).toBeVisible();
  // Live workspace never implies Kaggle follow-ups during the interview.
  await expect(page.getByText(/Remote AI \(Kaggle\) enabled/i)).toHaveCount(0);
});

test("report review previews exact answers, pre-unticks flagged, omits unticked distinctive word, and marks done", async ({
  page,
  request,
}) => {
  const answer1Text =
    "I diagnosed a query timeout by profiling slow joins with KeepAlphaTelemetry.";
  const answer2Text =
    "I weighed cache invalidation trade-offs with UntickedDistinctiveKestrel metrics.";
  const answer3Text =
    "My target salary expectation is around 180000 with PayFlaggedQuartz details.";

  await installSpeechStub(page, { speakDurationMs: 50 });
  await page.goto("/interview/live");
  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=([^&]+)/);
  const sessionId = new URL(page.url()).searchParams.get("session");
  expect(sessionId).toBeTruthy();

  await expect(page.getByText("Listening", { exact: true }).first()).toBeVisible();
  await page.getByRole("button", { name: "Type instead" }).click();

  for (const text of [answer1Text, answer2Text, answer3Text]) {
    await expect(page.getByLabel("Type your answer")).toBeEnabled();
    await page.getByLabel("Type your answer").fill(text);
    await page.getByRole("button", { name: "Submit answer" }).click();
    await expect(page.getByText(text)).toBeVisible();
  }

  await page.getByRole("button", { name: "End interview", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Interview report" })).toBeVisible();
  await expect(page.getByText("Local analysis only", { exact: true })).toBeVisible();

  // Fetch session turns to know the exact answer_ids for payload verification.
  const sessionRes = await request.get(`${apiOrigin}/interview/live/sessions/${sessionId}`);
  const sessionData = (await sessionRes.json()) as {
    turns: { answer_id?: string; text: string }[];
  };
  const candidateTurns = sessionData.turns.filter((t) => Boolean(t.answer_id));
  expect(candidateTurns).toHaveLength(3);
  const ans1Id = candidateTurns[0].answer_id!;
  const ans2Id = candidateTurns[1].answer_id!;
  const ans3Id = candidateTurns[2].answer_id!;

  // Nothing is sent before clicking "Review with Kaggle".
  const callsBeforePreview = await getCalls(request);
  expect(
    callsBeforePreview.filter((c) => c.path.includes(`/sessions/${sessionId}/review`)),
  ).toHaveLength(0);

  // Step 1: open per-answer preview.
  await page.getByRole("button", { name: "Review with Kaggle", exact: true }).click();

  const reviewDisclosure = page.locator("#kaggle-review-disclosure");
  await expect(reviewDisclosure).toBeVisible();
  await expect(reviewDisclosure).toContainText("only the answers you tick, exactly as shown");
  await expect(reviewDisclosure).toContainText("answers you leave unticked");

  // Every answer appears verbatim; local-only Q2 says "question stays on this Mac".
  const item1 = page.getByTestId(`review-preview-item-${ans1Id}`);
  const item2 = page.getByTestId(`review-preview-item-${ans2Id}`);
  const item3 = page.getByTestId(`review-preview-item-${ans3Id}`);

  await expect(item1).toContainText(answer1Text);
  await expect(item1.getByRole("checkbox")).toBeChecked();

  await expect(item2).toContainText("question stays on this Mac");
  await expect(item2).toContainText(answer2Text);
  await expect(item2.getByRole("checkbox")).toBeChecked();

  await expect(item3).toContainText(answer3Text);
  await expect(item3).toContainText("looks like it mentions pay");
  await expect(item3.getByRole("checkbox")).not.toBeChecked();

  // Still zero POST /review calls before pressing the send button.
  const callsAfterPreview = await getCalls(request);
  expect(
    callsAfterPreview.filter(
      (c) => c.method === "POST" && c.path === `/interview/live/sessions/${sessionId}/review`,
    ),
  ).toHaveLength(0);

  await expect(page.getByRole("button", { name: "Send 2 answers to Kaggle" })).toBeEnabled();

  // Untick Answer 2 (holding UntickedDistinctiveKestrel); also verify 0 ticked disables send.
  await item2.getByRole("checkbox").uncheck();
  await expect(page.getByRole("button", { name: "Send 1 answer to Kaggle" })).toBeEnabled();

  await item1.getByRole("checkbox").uncheck();
  await expect(page.getByRole("button", { name: "Send 0 answers to Kaggle" })).toBeDisabled();

  // Re-tick only Answer 1 and send with brief mock delay to observe progress state.
  await item1.getByRole("checkbox").check();
  expect(
    (await request.post(`${apiOrigin}/__live-review-mode`, { data: { delayMs: 250 } })).ok(),
  ).toBeTruthy();

  await page.getByRole("button", { name: "Send 1 answer to Kaggle" }).click();
  await expect(page.getByText(/Sending selected answers to your Kaggle notebook/i)).toBeVisible();

  // Reviewed Answer 1 shows as Done and cannot be ticked again.
  await expect(item1.getByText("Done", { exact: true })).toBeVisible();
  await expect(item1.getByRole("checkbox")).toBeDisabled();
  await expect(item1.getByRole("checkbox")).not.toBeChecked();

  // Model notes and outline appear under Answer 1, labelled "Remote AI" and "How to structure it".
  await expect(page.getByText("Includes remote AI notes (Kaggle)", { exact: true })).toBeVisible();
  await expect(page.getByText("Remote AI", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "How to structure it" })).toHaveCount(1);

  // Flagged Answer 3 can still be ticked by the owner afterwards.
  await item3.getByRole("checkbox").check();
  await expect(page.getByRole("button", { name: "Send 1 answer to Kaggle" })).toBeEnabled();

  // Verify POST /review sent { consent: true, answer_ids: [ans1Id] } only, excluding unticked answers.
  const callsAfterSend = await getCalls(request);
  const reviewCalls = callsAfterSend.filter(
    (c) => c.method === "POST" && c.path === `/interview/live/sessions/${sessionId}/review`,
  );
  expect(reviewCalls).toHaveLength(1);
  expect(reviewCalls[0]?.body).toEqual({ consent: true, answer_ids: [ans1Id] });
  const serializedBody = JSON.stringify(reviewCalls[0]?.body ?? {});
  expect(serializedBody).not.toContain(ans2Id);
  expect(serializedBody).not.toContain(ans3Id);
  expect(serializedBody).not.toContain("UntickedDistinctiveKestrel");
  expect(serializedBody).not.toContain("PayFlaggedQuartz");
});

test("report review shows plain error when Kaggle notebook is unreachable and keeps report local", async ({
  page,
  request,
  runtimeErrors,
}) => {
  await installSpeechStub(page, { speakDurationMs: 60 });
  await page.goto("/interview/live");
  await page.getByRole("button", { name: "Start interview", exact: true }).click();
  await expect(page).toHaveURL(/\/interview\/live\?session=([^&]+)/);

  await expect(page.getByText("Listening", { exact: true }).first()).toBeVisible();
  await page.getByRole("button", { name: "Type instead" }).click();
  await page
    .getByLabel("Type your answer")
    .fill("I rolled out staged migrations with automated verification checks.");
  await page.getByRole("button", { name: "Submit answer" }).click();
  await expect(page.getByText(/staged migrations/i)).toBeVisible();

  await page.getByRole("button", { name: "End interview", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Interview report" })).toBeVisible();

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

  // Account for Chromium's native network error log for the intentional HTTP 500 only.
  for (let i = runtimeErrors.length - 1; i >= 0; i -= 1) {
    if (/Failed to load resource: the server responded with a status of 500/.test(runtimeErrors[i])) {
      runtimeErrors.splice(i, 1);
    }
  }
});
