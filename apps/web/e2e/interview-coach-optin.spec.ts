import { expect, test } from "@playwright/test";
import type { CoachReviewRequest } from "../src/lib/interview-coach";

const localWord = "LocalRecordingJuniper";
const localWords = [{ w: localWord, start: 0, end: 0.8 }];
const localTranscript = `I tested the ${localWord} pipeline.`;
const revisedTranscript = "I tested a revised reporting pipeline.";

for (const replacement of [
  "typed edit",
  "empty transcription",
  "media upload with empty words",
] as const) {
  test(`Interview Coach asks before sending each answer after a ${replacement}`, async ({ page }) => {
    await page.route("**/api/interview-coach/context", (route) => route.fulfill({
      json: {
        kaggle_35b: { state: "unchecked", ready: false, label: "Qwen4 35B", detail: "" },
        capabilities: {},
        applications: [],
        resumes: [],
      },
    }));
    await page.route("**/api/interview-coach/attempts?*", (route) => route.fulfill({ json: [] }));

    const submitted: CoachReviewRequest[] = [];
    let uploads = 0;
    await page.route("**/api/interview-coach/analyze-media", (route) => {
      uploads += 1;
      const secondResult =
        replacement === "media upload with empty words"
          ? { transcript: revisedTranscript, words: [], metrics: { duration_sec: 9 } }
          : { transcript: "", words: [], metrics: {} };
      return route.fulfill({
        json: {
          ...(uploads === 1
            ? { transcript: localTranscript, words: localWords, metrics: { duration_sec: 12 } }
            : secondResult),
          measured_signals: [],
          notes: [],
        },
      });
    });
    const dimension = { strengths: [], improvements: [] };
    await page.route("**/api/interview-coach/review", (route) => {
      const { use_kaggle, question, transcript } = route.request().postDataJSON();
      submitted.push(route.request().postDataJSON());
      return route.fulfill({
        json: {
          question, question_type: "intro", target_role: null,
          mode: use_kaggle ? "kaggle_qwen4_35b" : "offline_metrics",
          model: use_kaggle ? "Qwen4 35B" : null,
          guard: { ok: true, redacted_tokens: [] },
          report: {
            grade: "SILVER", headline: "Practice answer reviewed",
            overall: {
              result: "PASSED",
              alignment_with_role: dimension,
              clarity: dimension,
              confidence: dimension,
            },
            progress: [], action_plan: [], categories: [], transcript_issues: [],
            original_answer: transcript, optimized_answer: transcript,
          },
        },
      });
    });

    await page.goto("/coach");
    const optIn = page.getByRole("checkbox", {
      name: "Send this answer to my Kaggle notebook for AI feedback",
    });
    await expect(optIn).not.toBeChecked();
    await expect(optIn).toHaveAccessibleDescription(/question, answer transcript, and up to 6,000 characters/);
    await expect(page.getByText(/Audio, video, and recruiter mail are never sent/)).toBeVisible();

    const answer = page.getByRole("textbox", { name: "Answer transcript" });
    const review = page.getByRole("button", { name: "Get 14-category coached review" });
    await page.getByRole("button", { name: "Upload Audio / Video" }).click();
    const upload = page.getByLabel("Select recorded answer");
    const audio = { name: "practice.wav", mimeType: "audio/wav", buffer: Buffer.from("fixture") };
    await upload.setInputFiles(audio);
    await expect(answer).toHaveValue(localTranscript);
    await review.click();
    await expect(page.getByText("Made locally", { exact: true })).toBeVisible();

    await optIn.check();
    if (replacement === "empty transcription") {
      await upload.setInputFiles(audio);
      await expect(answer).toHaveValue("");
      await expect(optIn).not.toBeChecked();
      await answer.fill(revisedTranscript);
    } else if (replacement === "media upload with empty words") {
      await upload.setInputFiles(audio);
      await expect(answer).toHaveValue(revisedTranscript);
      await expect(optIn).not.toBeChecked();
    } else {
      await answer.fill(revisedTranscript);
      await expect(optIn).not.toBeChecked();
    }
    await optIn.check();
    await review.click();
    await expect(page.getByText("Made with Kaggle · Qwen4 35B", { exact: true })).toBeVisible();
    await expect(optIn).not.toBeChecked();

    expect(submitted[0]).toMatchObject({
      use_kaggle: false, transcript: localTranscript, words: localWords,
    });
    expect(submitted[1]).toMatchObject({
      use_kaggle: true,
      transcript: revisedTranscript,
      words: null,
      metrics: replacement === "media upload with empty words" ? { duration_sec: 9 } : null,
    });
    expect(JSON.stringify(submitted[1])).not.toContain(localWord);

    await page.getByRole("button", { name: "Clear for retake" }).click();
    await answer.fill("I verified the revised pipeline against the test data.");
    await review.click();
    await expect(page.getByText("Made locally", { exact: true })).toBeVisible();
    expect(submitted.map((request) => request.use_kaggle)).toEqual([false, true, false]);
  });
}
