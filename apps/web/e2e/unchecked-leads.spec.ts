import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

// The file before this one leaves an application for the same job, which
// replaces the button this test counts as soon as the page has read it.
test.beforeEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});

test("unchecked leads stay apart from checked jobs and cannot be applied to", async ({ page }) => {
  await page.goto("/matches");
  await expect(page.getByRole("main").getByText("1 unchecked lead is not in this list.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Synthetic Lead Engineer" })).toHaveCount(0);
  const apply = page.getByRole("listitem").getByRole("button", { name: /apply|queue/i });
  await expect(apply).toHaveCount(1);

  await page.getByRole("link", { name: "Show it" }).click();
  await expect(page).toHaveURL(/leads=true/);
  const lead = page.getByRole("listitem").filter({
    has: page.getByRole("heading", { name: "Synthetic Lead Engineer" }),
  });
  await expect(lead.getByText("From the career-ops Map, not checked with the employer")).toBeVisible();
  await expect(lead.getByText(/(posted|first seen) (today|\d+ days? ago)/)).toBeVisible();
  await expect(apply).toHaveCount(0);

  await page.getByRole("link", { name: "Back to checked jobs" }).click();
  await expect(page).not.toHaveURL(/leads=/);
  await expect(page.getByRole("main").getByText("1 unchecked lead is not in this list.")).toBeVisible();
});
