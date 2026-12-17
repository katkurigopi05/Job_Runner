import fs from "node:fs";
import { chromium, expect, test, type Page } from "@playwright/test";

const API_URL = process.env.LIVE_E2E_API_URL ?? "http://127.0.0.1:8100";
const WEB_URL = process.env.LIVE_E2E_WEB_URL ?? "http://127.0.0.1:3101";
const AUDIO_DIR = process.env.LIVE_E2E_AUDIO_DIR ?? "/private/tmp/jr-interview-work/e2e-audio";
const WAV_MAIN = process.env.LIVE_E2E_WAV_MAIN ?? `${AUDIO_DIR}/answers-1-and-2.wav`;
const WAV_RECOVERY = process.env.LIVE_E2E_WAV_RECOVERY ?? `${AUDIO_DIR}/answer3.wav`;
const WAV_PAUSE = process.env.LIVE_E2E_WAV_PAUSE ?? `${AUDIO_DIR}/answer1.wav`;

const ANSWER_1_DISTINCTIVE = [
  "migration",
  "postgresql",
  "partitioning",
  "composite",
  "contention",
  "staging",
  "latency",
  "rollback",
  "checkpoint",
  "deployment",
];

const ANSWER_2_DISTINCTIVE = [
  "pipeline",
  "deterministic",
  "reconciliation",
  "caching",
  "synthetic",
  "timeout",
  "telemetry",
  "operators",
];

const ANSWER_3_DISTINCTIVE = [
  "scheduling",
  "bottleneck",
  "ingestion",
  "backpressure",
  "throughput",
  "simulation",
  "consumption",
  "dashboards",
];

function percentile(values: number[], pct: number): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.ceil((pct / 100) * sorted.length) - 1);
  return Math.round(sorted[idx]);
}

function matchedDistinctiveWords(transcript: string, words: readonly string[]) {
  const lower = transcript.toLowerCase();
  const matched = words.filter((word) => {
    if (word === "postgresql") return /postgre\s*s(ql)?|postgres/.test(lower);
    return lower.includes(word);
  });
  return {
    matched,
    missed: words.filter((word) => !matched.includes(word)),
    ratio: words.length > 0 ? matched.length / words.length : 0,
  };
}

async function installLocalVoiceStub(page: Page) {
  await page.addInitScript(() => {
    const nativeVoices =
      typeof window.speechSynthesis?.getVoices === "function"
        ? window.speechSynthesis.getVoices().filter((v) => v.localService === true).length
        : 0;

    const localVoice = {
      voiceURI: "com.apple.voice.local.RealE2E",
      name: "Local System Voice (E2E)",
      lang: "en-US",
      localService: true,
      default: true,
    };
    const state = {
      nativeLocalVoiceCount: nativeVoices,
      spoken: [] as { text: string; voiceURI: string | null; localService: boolean | null }[],
      cancelCount: 0,
      timers: [] as number[],
    };
    (window as unknown as Record<string, unknown>).__realE2ESpeech = state;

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
        });
        utterance.onstart?.({});
        const timer = window.setTimeout(() => {
          this.speaking = false;
          utterance.onend?.({});
        }, 80);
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
  });
}

interface LatencyTracker {
  partialLatenciesMs: number[];
  finalizeLatenciesMs: number[];
  partialTexts: string[];
  checkpointCount: number;
  failedRequests: { method: string; url: string; status: number }[];
}

function attachNetworkTracker(page: Page): LatencyTracker {
  const tracker: LatencyTracker = {
    partialLatenciesMs: [],
    finalizeLatenciesMs: [],
    partialTexts: [],
    checkpointCount: 0,
    failedRequests: [],
  };
  const starts = new WeakMap<object, number>();

  page.on("request", (req) => {
    if (req.url().includes("/api/interview/live/")) {
      starts.set(req, Date.now());
    }
  });

  page.on("response", async (res) => {
    const req = res.request();
    const url = req.url();
    if (!url.includes("/api/interview/live/")) return;
    const started = starts.get(req);
    const elapsed = started ? Date.now() - started : 0;

    if (res.status() >= 400) {
      tracker.failedRequests.push({ method: req.method(), url, status: res.status() });
    }

    if (req.method() === "PUT" && /\/answers\/[^/]+\/audio(\?|$)/.test(url) && res.ok()) {
      tracker.partialLatenciesMs.push(elapsed);
      try {
        const body = (await res.json()) as { text?: string };
        if (body?.text) tracker.partialTexts.push(body.text);
      } catch {
        // Ignore body read error if page navigated away.
      }
    } else if (req.method() === "POST" && /\/answers\/[^/]+\/finalize$/.test(url) && res.ok()) {
      tracker.finalizeLatenciesMs.push(elapsed);
    } else if (req.method() === "PUT" && /\/checkpoint$/.test(url) && res.ok()) {
      tracker.checkpointCount += 1;
    }
  });

  return tracker;
}

test.describe("live interview real-stack E2E", () => {
  test.skip(process.env.LIVE_E2E !== "1", "Real-stack E2E runs only when LIVE_E2E=1");

  test("real API + faster-whisper + browser: setup, two spoken answers, report, and history", async ({
    request,
  }) => {
    expect(fs.existsSync(WAV_MAIN), `Missing synthetic WAV fixture: ${WAV_MAIN}`).toBe(true);

    // Verify GET /interview/live/readiness directly against the real API without calling Kaggle.
    const readinessStart = Date.now();
    const readinessRes = await request.get(`${API_URL}/interview/live/readiness`);
    const readinessMs = Date.now() - readinessStart;
    expect(readinessRes.ok()).toBe(true);
    const readiness = (await readinessRes.json()) as {
      whisper_model: string;
      whisper_loaded: boolean;
      ffmpeg: boolean;
      kaggle_state: string;
      remote_available: boolean;
      disclosure: { sends: string[]; never_sends: string[] };
    };
    expect(readiness.whisper_model).toBe("base.en");
    expect(readiness.ffmpeg).toBe(true);
    expect(readiness.disclosure.sends.length).toBeGreaterThan(0);
    expect(readiness.disclosure.never_sends.length).toBeGreaterThan(0);

    const browser = await chromium.launch({
      headless: true,
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        `--use-file-for-fake-audio-capture=${WAV_MAIN}`,
      ],
    });

    try {
      const context = await browser.newContext({ baseURL: WEB_URL });
      const page = await context.newPage();
      const runtimeErrors: string[] = [];
      page.on("pageerror", (error) => runtimeErrors.push(`pageerror: ${error.message}`));
      page.on("console", (msg) => {
        if (msg.type() === "error") runtimeErrors.push(`console.error: ${msg.text()}`);
      });

      const tracker = attachNetworkTracker(page);
      await installLocalVoiceStub(page);

      // 1. Setup screen: local only, remote AI off by default
      await page.goto("/interview/live");
      await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();
      await expect(page.getByText(/base\.en/)).toBeVisible();
      const remoteCheckbox = page.getByRole("checkbox", { name: /Enable remote AI/i });
      await expect(remoteCheckbox).not.toBeChecked();
      await expect(remoteCheckbox).toBeDisabled();

      // 2. Start interview; first question appears and is spoken
      await page.getByRole("button", { name: "Start interview", exact: true }).click();
      await expect(page).toHaveURL(/\/interview\/live\?session=([0-9a-f-]+)/);
      const sessionId = new URL(page.url()).searchParams.get("session");
      expect(sessionId).toBeTruthy();

      await expect
        .poll(async () => {
          return await page.evaluate(() => {
            const stub = (window as unknown as { __realE2ESpeech?: { spoken: unknown[] } })
              .__realE2ESpeech;
            return stub?.spoken.length ?? 0;
          });
        })
        .toBeGreaterThanOrEqual(1);

      // 3. Partial transcript appears in the live UI while Answer 1 is still speaking
      const liveTranscript = page.getByLabel("Live transcript");
      await expect
        .poll(
          async () => {
            const text = (await liveTranscript.textContent()) ?? "";
            return (
              text.trim().length > 0 &&
              !/Your words will appear here|Waiting for the current question|Finalizing transcript/i.test(
                text,
              )
            );
          },
          { timeout: 25_000 },
        )
        .toBe(true);
      const observedPartialText = ((await liveTranscript.textContent()) ?? "").trim();

      // 4. Wait for Answer 1 auto-VAD finalize + Question 2
      await expect
        .poll(
          async () => {
            const res = await request.get(`${API_URL}/interview/live/sessions/${sessionId}`);
            if (!res.ok()) return 0;
            const data = (await res.json()) as { turns: { answer_id?: string }[] };
            return data.turns.filter((t) => Boolean(t.answer_id)).length;
          },
          { timeout: 45_000 },
        )
        .toBeGreaterThanOrEqual(1);

      // 5. Wait for Answer 2 auto-VAD finalize + Question 3
      await expect
        .poll(
          async () => {
            const res = await request.get(`${API_URL}/interview/live/sessions/${sessionId}`);
            if (!res.ok()) return 0;
            const data = (await res.json()) as { turns: { answer_id?: string }[] };
            return data.turns.filter((t) => Boolean(t.answer_id)).length;
          },
          { timeout: 55_000 },
        )
        .toBeGreaterThanOrEqual(2);

      // Inspect persisted turns through the real API
      const sessionRes = await request.get(`${API_URL}/interview/live/sessions/${sessionId}`);
      expect(sessionRes.ok()).toBe(true);
      const sessionData = (await sessionRes.json()) as {
        id: string;
        state: string;
        turns: { seq: number; kind?: string; answer_id?: string; text: string }[];
      };
      const candidateTurns = sessionData.turns.filter((t) => Boolean(t.answer_id));
      expect(candidateTurns.length).toBeGreaterThanOrEqual(2);

      const ans1Eval = matchedDistinctiveWords(candidateTurns[0].text, ANSWER_1_DISTINCTIVE);
      const ans2Eval = matchedDistinctiveWords(candidateTurns[1].text, ANSWER_2_DISTINCTIVE);
      expect(ans1Eval.matched.length).toBeGreaterThanOrEqual(5);
      expect(ans2Eval.matched.length).toBeGreaterThanOrEqual(4);

      // 6. End interview -> verify report -> verify history lists the session
      await page.getByRole("button", { name: "End interview", exact: true }).click();
      await expect(page.getByRole("heading", { name: "Interview report" })).toBeVisible({
        timeout: 20_000,
      });
      await expect(page.getByText("Local analysis only", { exact: true })).toBeVisible();
      await expect(page.getByText("Measured delivery totals")).toBeVisible();

      await page.getByRole("link", { name: "Past sessions", exact: true }).click();
      await expect(page).toHaveURL(/\/interview\/history$/);
      await expect(
        page.locator(`a[href="/interview/live?session=${sessionId}"]`),
      ).toBeVisible();

      const speechMeta = await page.evaluate(
        () => (window as unknown as { __realE2ESpeech?: unknown }).__realE2ESpeech,
      );

      console.log(
        "REAL_E2E_MAIN_METRICS=" +
          JSON.stringify({
            sessionId,
            readinessMs,
            readinessKaggleState: readiness.kaggle_state,
            speechMeta,
            observedPartialSample: observedPartialText.slice(0, 120),
            partialChunksCount: tracker.partialLatenciesMs.length,
            partialLatencyMs: {
              min: tracker.partialLatenciesMs.length ? Math.min(...tracker.partialLatenciesMs) : null,
              p50: percentile(tracker.partialLatenciesMs, 50),
              p95: percentile(tracker.partialLatenciesMs, 95),
              max: tracker.partialLatenciesMs.length ? Math.max(...tracker.partialLatenciesMs) : null,
            },
            finalizeLatenciesMs: tracker.finalizeLatenciesMs,
            answer1: {
              transcript: candidateTurns[0].text,
              matchedCount: ans1Eval.matched.length,
              totalDistinctive: ANSWER_1_DISTINCTIVE.length,
              matched: ans1Eval.matched,
              missed: ans1Eval.missed,
            },
            answer2: {
              transcript: candidateTurns[1].text,
              matchedCount: ans2Eval.matched.length,
              totalDistinctive: ANSWER_2_DISTINCTIVE.length,
              matched: ans2Eval.matched,
              missed: ans2Eval.missed,
            },
            failedRequests: tracker.failedRequests,
          }),
      );

      expect(runtimeErrors, "browser runtime/console errors").toEqual([]);
    } finally {
      await browser.close();
    }
  });

  test("real API + faster-whisper + browser: refresh mid-answer recovers and finalizes", async ({
    request,
  }) => {
    expect(fs.existsSync(WAV_RECOVERY), `Missing synthetic WAV fixture: ${WAV_RECOVERY}`).toBe(
      true,
    );

    const browser = await chromium.launch({
      headless: true,
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        `--use-file-for-fake-audio-capture=${WAV_RECOVERY}`,
      ],
    });

    try {
      const context = await browser.newContext({ baseURL: WEB_URL });
      const page = await context.newPage();
      const runtimeErrors: string[] = [];
      page.on("pageerror", (error) => runtimeErrors.push(`pageerror: ${error.message}`));
      page.on("console", (msg) => {
        if (msg.type() === "error") runtimeErrors.push(`console.error: ${msg.text()}`);
      });

      const tracker = attachNetworkTracker(page);
      await installLocalVoiceStub(page);

      await page.goto("/interview/live");
      await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();
      await page.getByRole("button", { name: "Start interview", exact: true }).click();
      await expect(page).toHaveURL(/\/interview\/live\?session=([0-9a-f-]+)/);
      const sessionId = new URL(page.url()).searchParams.get("session");
      expect(sessionId).toBeTruthy();

      // Wait until real partial text AND debounced checkpoint (open_answer_id) have landed mid-answer.
      await expect
        .poll(
          async () => {
            if (tracker.partialLatenciesMs.length < 3 || tracker.checkpointCount < 1) return false;
            const res = await request.get(`${API_URL}/interview/live/sessions/${sessionId}`);
            if (!res.ok()) return false;
            const data = (await res.json()) as {
              checkpoint: { phase: string; open_answer_id: string | null };
              turns: { answer_id?: string }[];
            };
            return (
              data.checkpoint.phase === "LISTENING" &&
              Boolean(data.checkpoint.open_answer_id) &&
              data.turns.filter((t) => Boolean(t.answer_id)).length === 0
            );
          },
          { timeout: 25_000 },
        )
        .toBe(true);

      // Refresh mid-answer while Answer 3 is still being spoken
      await page.reload();

      // Recovery calls GET /sessions/{id}, finalizes buffered audio on real faster-whisper, and asks next question
      await expect
        .poll(
          async () => {
            const res = await request.get(`${API_URL}/interview/live/sessions/${sessionId}`);
            if (!res.ok()) return false;
            const data = (await res.json()) as {
              turns: { kind?: string; answer_id?: string }[];
            };
            const answers = data.turns.filter((t) => Boolean(t.answer_id)).length;
            const questions = data.turns.filter((t) => Boolean(t.kind)).length;
            return answers >= 1 && questions >= 2;
          },
          { timeout: 30_000 },
        )
        .toBe(true);

      const recoveredRes = await request.get(`${API_URL}/interview/live/sessions/${sessionId}`);
      const recovered = (await recoveredRes.json()) as {
        turns: { answer_id?: string; text: string }[];
      };
      const recoveredAns = recovered.turns.find((t) => Boolean(t.answer_id));
      expect(recoveredAns?.text.trim().length).toBeGreaterThan(0);
      const ans3Eval = matchedDistinctiveWords(recoveredAns?.text ?? "", ANSWER_3_DISTINCTIVE);

      // Cleanly end the recovered session
      await page.getByRole("button", { name: "End interview", exact: true }).click();
      await expect(page.getByRole("heading", { name: "Interview report" })).toBeVisible({
        timeout: 20_000,
      });

      console.log(
        "REAL_E2E_RECOVERY_METRICS=" +
          JSON.stringify({
            sessionId,
            partialChunksCount: tracker.partialLatenciesMs.length,
            partialLatencyMs: {
              p50: percentile(tracker.partialLatenciesMs, 50),
              p95: percentile(tracker.partialLatenciesMs, 95),
            },
            finalizeLatenciesMs: tracker.finalizeLatenciesMs,
            recoveredTranscript: recoveredAns?.text ?? "",
            matchedCount: ans3Eval.matched.length,
            totalDistinctive: ANSWER_3_DISTINCTIVE.length,
            matched: ans3Eval.matched,
            missed: ans3Eval.missed,
            failedRequests: tracker.failedRequests,
          }),
      );

      expect(runtimeErrors, "browser runtime/console errors").toEqual([]);
    } finally {
      await browser.close();
    }
  });

  test("real API + faster-whisper + browser: pause mid-answer and resume rotates answer id without 409", async ({
    request,
  }) => {
    expect(fs.existsSync(WAV_PAUSE), `Missing synthetic WAV fixture: ${WAV_PAUSE}`).toBe(true);

    const browser = await chromium.launch({
      headless: true,
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        `--use-file-for-fake-audio-capture=${WAV_PAUSE}`,
      ],
    });
    const context = await browser.newContext();
    const page = await context.newPage();
    const runtimeErrors: string[] = [];
    page.on("pageerror", (err) => runtimeErrors.push(err.message));
    page.on("console", (msg) => {
      if (msg.type() === "error") runtimeErrors.push(msg.text());
    });

    const tracker = attachNetworkTracker(page);
    const audioPuts: { phase: string; answerId: string; seq: string | null; status: number }[] = [];
    let phase = "init";
    page.on("response", (res) => {
      const req = res.request();
      if (req.method() !== "PUT") return;
      const m = new URL(req.url()).pathname.match(/\/answers\/([^/]+)\/audio$/);
      if (!m) return;
      audioPuts.push({
        phase,
        answerId: m[1],
        seq: new URL(req.url()).searchParams.get("seq"),
        status: res.status(),
      });
    });

    try {
      await installLocalVoiceStub(page);
      await page.goto(`${WEB_URL}/interview/live`, { waitUntil: "domcontentloaded" });
      await expect(page.getByText("Local engine ready", { exact: true })).toBeVisible();
      await expect(
        page.getByRole("checkbox", { name: /Enable remote AI \(Kaggle\)/i }),
      ).not.toBeChecked();

      await page.getByRole("button", { name: "Start interview", exact: true }).click();
      await expect(page).toHaveURL(/\/interview\/live\?session=/);
      const sessionId = new URL(page.url()).searchParams.get("session");
      expect(sessionId).toBeTruthy();

      await page.getByRole("button", { name: /Push-to-talk:/i }).click();
      const ptt = page.getByRole("button", { name: /Hold to speak/i });
      await expect(ptt).toBeEnabled();

      phase = "before_pause";
      await ptt.dispatchEvent("pointerdown", { pointerId: 1, button: 0 });
      await expect
        .poll(
          () => audioPuts.filter((p) => p.phase === "before_pause" && p.status === 200).length,
          { timeout: 20_000 },
        )
        .toBeGreaterThanOrEqual(2);
      const beforeIds = [
        ...new Set(audioPuts.filter((p) => p.phase === "before_pause").map((p) => p.answerId)),
      ];
      expect(beforeIds).toHaveLength(1);

      phase = "paused";
      await page.getByRole("button", { name: "Pause", exact: true }).click();
      await expect(page.getByRole("button", { name: "Resume interview", exact: true })).toBeVisible();
      await page.waitForTimeout(600);

      phase = "after_resume";
      await page.getByRole("button", { name: "Resume interview", exact: true }).click();
      await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeVisible();
      await expect(ptt).toBeEnabled();

      await ptt.dispatchEvent("pointerdown", { pointerId: 2, button: 0 });
      await expect
        .poll(
          () => audioPuts.filter((p) => p.phase === "after_resume" && p.status === 200).length,
          { timeout: 20_000 },
        )
        .toBeGreaterThanOrEqual(3);

      const afterPuts = audioPuts.filter((p) => p.phase === "after_resume");
      const afterIds = [...new Set(afterPuts.map((p) => p.answerId))];
      expect(afterIds).toHaveLength(1);
      expect(afterIds[0]).not.toBe(beforeIds[0]);
      expect(afterPuts[0]?.seq).toBe("0");
      expect(audioPuts.some((p) => p.status === 409)).toBe(false);
      await expect(page.getByText(/Audio stream closed for this answer/i)).toHaveCount(0);
      await expect(page.getByText("Online", { exact: true })).toBeVisible();

      // Release PTT (label switches to "Release to send answer" while held) and verify finalize.
      phase = "finalizing";
      await page
        .getByRole("button", { name: /Release to send answer/i })
        .dispatchEvent("pointerup", { pointerId: 2, button: 0 });
      await expect
        .poll(
          async () => {
            const res = await request.get(`${API_URL}/interview/live/sessions/${sessionId}`);
            if (!res.ok()) return false;
            const data = (await res.json()) as {
              turns: { answer_id?: string; text?: string }[];
            };
            return data.turns.some(
              (t) => t.answer_id === afterIds[0] && Boolean(t.text?.trim().length),
            );
          },
          { timeout: 30_000 },
        )
        .toBe(true);

      await page.getByRole("button", { name: "End interview", exact: true }).click();
      await expect(page.getByRole("heading", { name: "Interview report" })).toBeVisible({
        timeout: 20_000,
      });

      console.log(
        "REAL_E2E_PAUSE_RESUME_METRICS=" +
          JSON.stringify({
            sessionId,
            beforeAnswerId: beforeIds[0],
            afterAnswerId: afterIds[0],
            beforeChunks: audioPuts.filter((p) => p.phase === "before_pause").length,
            afterChunks: afterPuts.length,
            finalizeLatenciesMs: tracker.finalizeLatenciesMs,
            failedRequests: tracker.failedRequests,
          }),
      );

      expect(tracker.failedRequests).toEqual([]);
      expect(runtimeErrors, "browser runtime/console errors").toEqual([]);
    } finally {
      await browser.close();
    }
  });
});
