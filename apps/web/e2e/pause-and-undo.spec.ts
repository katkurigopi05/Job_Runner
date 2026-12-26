import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

test.beforeEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});
test.afterEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});

test("sending can be paused, approved into, and continued from the review page", async ({ page, request }) => {
  const isPaused = async () => (await (await request.get(`${apiOrigin}/crawl/controls`)).json()).sending_paused;
  await request.post(`${apiOrigin}/__approval`, { data: { review: { filled: [], unanswered: [] } } });
  await page.goto("/review");
  const pause = page.getByRole("switch", { name: "Pause sending" });
  await expect(pause).not.toBeChecked();
  await expect(page.getByText("Sending is on.")).toBeVisible();

  await pause.click();
  await expect(pause).toBeChecked();
  await expect(page.getByText("Sending is paused. No application starts, and none is sent.")).toBeVisible();
  expect(await isPaused()).toBe(true);

  await page.getByRole("button", { name: "Approve & submit", exact: true }).click();
  await expect(page.getByText("1 approved application will be sent when sending continues.")).toBeVisible();

  await page.reload();
  await expect(pause).toBeChecked();
  await expect(page.getByText("1 waiting.")).toBeVisible();

  await pause.click();
  await expect(pause).not.toBeChecked();
  await expect(page.getByText("1 approved application is queued to be sent.")).toBeVisible();
  expect(await isPaused()).toBe(false);
});

test("a job marked not for me can be put back from the matches page", async ({ page, request }) => {
  const route = `${apiOrigin}/matches/synthetic-match/decision`;
  await request.post(route, { data: { decision: "skipped", reason: "salary" } });
  await page.goto("/matches");
  const card = page.getByRole("listitem").filter({
    has: page.getByRole("heading", { name: "Software Engineer, Agent Tools" }),
  });
  await expect(card.getByText("Marked not for me.")).toBeVisible();

  await card.getByRole("button", { name: "Undo", exact: true }).click();

  await expect(card.getByText("Marked not for me.")).toHaveCount(0);
  await expect(card).toBeVisible();
  const [match] = await (await request.get(`${apiOrigin}/matches`)).json();
  expect(match.decision).toBeNull();
});
