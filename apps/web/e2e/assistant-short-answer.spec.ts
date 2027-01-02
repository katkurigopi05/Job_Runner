import { expect, test } from "./silent";

const REPLY = [
  "- Engineer at Example Labs [P1]: Needs PostgreSQL, and Kafka is a plus.",
  "",
  "Picked from the 15 closest jobs found. There may be others.",
  "",
  "Search details:",
  "```text",
  "Searched 75 of 75 open postings.",
  "```",
  "",
  "Source text [P1]:",
  "```text",
  "Must know PostgreSQL.",
  "```",
].join("\n");

test("the short answer is shown, with the counts and the job's text one click away", async ({ page }) => {
  await page.route("**/api/chat/stream", (route) =>
    route.fulfill({
      contentType: "application/x-ndjson",
      body: JSON.stringify({ type: "done", reply: { provider: "kaggle", local: false, reply: REPLY } }) + "\n",
    }),
  );
  await page.goto("/chat");
  await page.getByPlaceholder("Ask about your applications or open postings…").fill("Find one job and say what it needs");
  await page.getByRole("button", { name: "Send", exact: true }).click();

  await expect(page.getByText("Needs PostgreSQL, and Kafka is a plus.")).toBeVisible();
  const counts = page.getByText("Searched 75 of 75 open postings.");
  const text = page.getByText("Must know PostgreSQL.", { exact: true });
  await expect(counts).toBeHidden();
  await expect(text).toBeHidden();
  await page.getByText("How this was searched").click();
  await expect(counts).toBeVisible();
  await page.getByText("Show source text (1)").click();
  await expect(text).toBeVisible();
});
