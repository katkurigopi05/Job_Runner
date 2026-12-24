import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("the guard is switched off and on, says what that allows, and survives a reload", async ({ page }) => {
  await page.goto("/resumes");
  const guard = page.getByRole("switch", { name: "Fabrication guard" });
  await expect(guard).toBeChecked();
  await expect(page.getByText("The new wording is refused")).toBeVisible();

  await guard.click();
  await expect(guard).not.toBeChecked();
  await expect(guard).toHaveAccessibleDescription(/kept and marked unverified on the review screen/);
  await page.reload();
  await expect(guard).not.toBeChecked();

  await guard.click();
  await expect(guard).toBeChecked();
});

test("a guard set where the API was started cannot be switched here", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__guard`, { data: { on: true, fixed: true } });
  await page.goto("/resumes");
  await expect(page.getByRole("switch", { name: "Fabrication guard" })).toBeDisabled();
  await expect(page.getByText("so it cannot be switched here")).toBeVisible();
});

test("the review screen marks a line the résumé does not back", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__resume-review`, { data: { guardOff: true } });
  await page.goto("/review");
  await expect(page.getByText("Unverified: your résumé does not back this")).toBeVisible();
  await expect(page.getByText("names a tool no source has: Kafka")).toBeVisible();
  await expect(page.getByText("The fabrication guard was off for this résumé")).toBeVisible();
  await expect(page.getByText("Anything that tried was rejected")).toHaveCount(0);
});
