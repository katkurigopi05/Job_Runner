import { expect, test } from "@playwright/test";

test("setup shows the local machine readings with their units", async ({ page }) => {
  await page.goto("/setup");
  const card = page.getByRole("region", { name: "This Mac" });

  await expect(card.getByText("load (1 / 5 / 15 min)", { exact: true })).toBeVisible();
  await expect(card.getByText("1.25 / 1.1 / 0.95", { exact: true })).toBeVisible();
  await expect(card.getByText("8 GiB / 16 GiB", { exact: true })).toBeVisible();
  await expect(card.getByText("2 h 5 min", { exact: true })).toBeVisible();
  await expect(card.getByText("API memory peak", { exact: true })).toBeVisible();
  await expect(card.getByText("384 MiB", { exact: true })).toBeVisible();
});
