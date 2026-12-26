import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const DAY_MS = 86_400_000;
const daysAgo = (days: number) => new Date(Date.now() - days * DAY_MS).toISOString();
const listing = {
  posting_id: "synthetic-posting", url: "https://careers.example.com/jobs/agent-tools",
  source: "greenhouse|careers.example.com", closed: false, decision: null,
};

test.beforeEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});
test.afterAll(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});

test("a card says when its board last listed it, and that it is listed elsewhere", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__match-fields`, {
    data: {
      last_seen_at: daysAgo(23),
      sources: [listing, { ...listing, url: "https://jobs.lever.co/example/202", source: "lever|jobs.lever.co" }],
    },
  });
  await page.goto("/matches");
  const card = page.getByRole("listitem").filter({
    has: page.getByRole("heading", { name: "Software Engineer, Agent Tools" }),
  });
  await expect(card.getByText("Last seen on the job board 23 days ago. It may be closed.")).toBeVisible();
  await expect(card.getByText("Listed in 2 places")).toBeVisible();
});

test("a card seen within 14 days says nothing about it", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__match-fields`, { data: { last_seen_at: daysAgo(13) } });
  await page.goto("/matches");
  await expect(page.getByRole("heading", { name: "Software Engineer, Agent Tools" })).toBeVisible();
  await expect(page.getByText("Last seen on the job board")).toHaveCount(0);
});
