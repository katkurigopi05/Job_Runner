import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;

test.beforeEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});

test("the week's to-do list is in order and links to the page for each", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__week-actions`, {
    data: [
      { kind: "interview", sentence: "You have an interview tomorrow.", count: 1, why: "The date is fixed.", href: "/tracker", link_label: "Open the tracker" },
      { kind: "approvals", sentence: "2 applications are waiting for your approval.", count: 2, why: "Nothing is sent until you approve it.", href: "/review", link_label: "Review them" },
    ],
  });
  await page.goto("/");

  const items = page.getByRole("list", { name: "To do this week" }).getByRole("listitem");
  await expect(items).toHaveCount(2);
  await expect(items.nth(0)).toContainText("You have an interview tomorrow.");
  await expect(items.nth(1)).toContainText("Nothing is sent until you approve it.");
  await items.nth(1).getByRole("link", { name: "Review them" }).click();
  await expect(page).toHaveURL(/\/review$/);
});

test("an empty week says so", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Nothing needs you this week.").filter({ visible: true })).toBeVisible();
  await expect(page.getByRole("list", { name: "To do this week" })).toHaveCount(0);
});
