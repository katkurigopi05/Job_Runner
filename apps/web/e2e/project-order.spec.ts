import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("a résumé whose projects only moved shows their order and does not say nothing changed", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__resume-review`, { data: { reordered: true } });
  await page.goto("/review");

  await expect(page.getByText("Your projects reordered for this job")).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: /Fire Forecasts|Job Search Tool/ })).toHaveText([
    "Fire Forecasts",
    "Job Search Tool",
  ]);
  await expect(page.getByText("No line was rewritten.")).toBeVisible();
  await expect(page.getByText("Tailoring changed nothing")).toHaveCount(0);
});

test("a résumé in its own order has no such panel", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__resume-review`, { data: {} });
  await page.goto("/review");

  await expect(page.getByText("Unverified", { exact: false }).or(page.getByText("1 line rewritten")).first()).toBeVisible();
  await expect(page.getByText("Your projects reordered for this job")).toHaveCount(0);
});
