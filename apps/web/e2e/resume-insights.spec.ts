import { test as base, expect, type Page } from "@playwright/test";

const test = base.extend<{ runtimeErrors: string[] }>({
  runtimeErrors: [async ({ page }, use) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error") errors.push(message.text());
    });
    await use(errors);
    expect(errors, "browser runtime/console errors").toEqual([]);
  }, { auto: true }],
});
const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

const approveButton = (page: Page) => page.getByRole("button", { name: "Approve & submit" });
const acknowledgeButtons = (page: Page) => page.getByRole("button", { name: "Acknowledge" });

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("acknowledging the blocking finding enables approval and survives a reload", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__resume-review`, { data: { mismatch: false } });
  await page.goto("/review");

  await expect(approveButton(page)).toBeDisabled();
  await expect(approveButton(page)).toHaveAccessibleDescription(
    /Approval is held: 1 blocking finding must be fixed or acknowledged/,
  );

  await acknowledgeButtons(page).click();
  await expect(page.getByText("Acknowledged for this version")).toBeVisible();
  await expect(approveButton(page)).toBeEnabled();
  await expect(page.getByText("Approval is held", { exact: false })).toHaveCount(0);

  await page.reload();
  await expect(approveButton(page)).toBeEnabled();
  await expect(acknowledgeButtons(page)).toHaveCount(0);

  await approveButton(page).click();
  await expect(page.getByText("Approved. The worker will send it, unless something has changed", { exact: false })).toBeVisible();
});

test("a profile mismatch has no button and keeps approval disabled", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__resume-review`, { data: { mismatch: true } });
  await page.goto("/review");

  // Two findings hold it, and only the one that is not a mismatch has a button.
  await expect(page.getByText("This must be fixed", { exact: false })).toBeVisible();
  await expect(acknowledgeButtons(page)).toHaveCount(1);
  await acknowledgeButtons(page).click();
  await expect(page.getByText("Acknowledged for this version")).toBeVisible();

  await expect(acknowledgeButtons(page)).toHaveCount(0);
  await expect(approveButton(page)).toBeDisabled();
  await expect(approveButton(page)).toHaveAccessibleDescription(
    /Approval is held: 1 profile mismatch must be fixed\./,
  );
});

test("the diff explains its line and the panel shows skills and seniority", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__resume-review`, { data: {} });
  await page.goto("/review");

  const toggle = page.getByRole("button", { name: "Why this changed" });
  const popover = page.getByRole("group", { name: "Why this line changed" });
  await expect(popover).toBeHidden();
  await toggle.click();
  await expect(popover).toContainText("Apache Spark backed");
  await expect(popover).toContainText("Résumé section: skills");
  await page.keyboard.press("Escape");
  await expect(popover).toBeHidden();
  await expect(toggle).toBeFocused();
  await toggle.click();
  await page.getByRole("heading", { name: "Review queue" }).click();
  await expect(popover).toBeHidden();

  await expect(page.getByRole("region", { name: "Transferable skills" })).toContainText(
    "The posting asks for Kafka. Your résumé backs Apache Spark.",
  );
  const seniority = page.getByRole("region", { name: "Seniority" });
  await expect(seniority).toContainText("Dated experience is below the stated minimum.");
  await expect(seniority).toContainText("4 years");
});
