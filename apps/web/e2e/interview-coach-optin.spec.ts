import { expect, test } from "@playwright/test";

test("Interview Coach asks before sending each answer to Kaggle", async ({ page }) => {
  await page.route("**/api/interview-coach/context", (route) => route.fulfill({
    json: {
      kaggle_35b: { state: "unchecked", ready: false, label: "Qwen4 35B", detail: "" },
      capabilities: {},
      applications: [],
      resumes: [],
    },
  }));
  await page.route("**/api/interview-coach/attempts?*", (route) => route.fulfill({ json: [] }));

  const choices: boolean[] = [];
  const dimension = { strengths: [], improvements: [] };
  await page.route("**/api/interview-coach/review", (route) => {
    const { use_kaggle, question, transcript } = route.request().postDataJSON();
    choices.push(use_kaggle);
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
  await answer.fill("I built and tested a sample reporting pipeline.");
  await review.click();
  await expect(page.getByText("Made locally", { exact: true })).toBeVisible();

  await optIn.check();
  await answer.fill("I tested a revised reporting pipeline.");
  await expect(optIn).not.toBeChecked();
  await optIn.check();
  await review.click();
  await expect(page.getByText("Made with Kaggle · Qwen4 35B", { exact: true })).toBeVisible();
  await expect(optIn).not.toBeChecked();

  await page.getByRole("button", { name: "Clear for retake" }).click();
  await answer.fill("I verified the revised pipeline against the test data.");
  await review.click();
  await expect(page.getByText("Made locally", { exact: true })).toBeVisible();
  expect(choices).toEqual([false, true, false]);
});
