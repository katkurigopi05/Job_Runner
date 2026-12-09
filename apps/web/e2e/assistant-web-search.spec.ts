import { expect, test } from "@playwright/test";

test("Kaggle web search starts on and can be switched off for the next question", async ({ page }) => {
  const requests: boolean[] = [];
  await page.route("**/api/chat/stream", async (route) => {
    const enabled = route.request().postDataJSON().web_search;
    requests.push(enabled);
    const reply = {
      provider: "kaggle",
      local: false,
      reply: enabled ? "See [W1]." : "Local context only.",
      web_sources: enabled ? [{ title: "Example", url: "https://example.org/" }] : [],
    };
    await route.fulfill({
      contentType: "application/x-ndjson",
      body: JSON.stringify({ type: "done", reply }) + "\n",
    });
  });
  await page.goto("/chat");
  await page.getByLabel("Model", { exact: true }).selectOption("kaggle");
  const toggle = page.getByRole("switch", { name: "Web search" });
  await expect(toggle).toBeChecked();
  await expect(toggle).toContainText("On");
  const question = page.getByPlaceholder("Ask about your applications or open postings…");
  await question.fill("What is a public release schedule?");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("link", { name: "[W1] Example" })).toHaveAttribute("href", "https://example.org/");
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  await expect(toggle).toContainText("Off");
  await question.fill("Explain the next step.");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Local context only.", { exact: true })).toBeVisible();
  await toggle.press("Space");
  await expect(toggle).toBeChecked();
  await question.fill("Check the public release notes again.");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("link", { name: "[W1] Example" })).toHaveCount(2);
  expect(requests).toEqual([true, false, true]);
});
