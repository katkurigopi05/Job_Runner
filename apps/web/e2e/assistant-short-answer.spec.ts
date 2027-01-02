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

test("a long answer is read from its first line, and a city's count names the city", async ({ page }) => {
  const lines = Array.from({ length: 40 }, (_, index) => `- Job ${index + 1} at Example Labs: needs SQL.`);
  const reply = {
    provider: "kaggle",
    local: false,
    reply: lines.join("\n"),
    sources: [{ label: "P1", posting_id: "1", title: "Data Analyst", company: "Example Labs", url: "https://example.org/", cited: true }],
    matched_role: "data analyst",
    matched_role_filter: "data_analyst",
    matched_kinds: [{ label: "data analyst", count: 1 }],
    postings_matched_total: 1,
    place_filter: "Los Angeles",
  };
  await page.route("**/api/chat/stream", (route) =>
    route.fulfill({
      contentType: "application/x-ndjson",
      body: [
        { type: "delta", text: lines.slice(0, 2).join("\n") },
        { type: "delta", text: "\n" + lines.slice(2).join("\n") },
        { type: "done", reply },
      ].map((frame) => JSON.stringify(frame)).join("\n") + "\n",
    }),
  );
  await page.goto("/chat");
  const question = page.getByPlaceholder("Ask about your applications or open postings…");
  for (const asked of ["What do data analyst jobs need?", "And in Los Angeles?"]) {
    await question.fill(asked);
    await page.getByRole("button", { name: "Send", exact: true }).click();
    await expect(question).toBeEnabled();
  }

  await expect(page.getByText("And in Los Angeles?", { exact: true })).toBeInViewport();
  await expect(page.getByText("Job 1 at Example Labs: needs SQL.", { exact: true }).last()).toBeInViewport();
  await expect(page.getByText("Job 40 at Example Labs: needs SQL.", { exact: true }).last()).not.toBeInViewport();
  await expect(page.getByText("1 open data analyst posting in Los Angeles").last()).toBeVisible();
  await expect(page.getByRole("link", { name: "see your whole search area on the feed" }).last()).toBeVisible();
  await expect(page.getByText("in your search area")).toHaveCount(0);
});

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
