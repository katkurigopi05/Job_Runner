import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

test("the typed path: consent, suggest, correct, pause, refresh, save and delete", async ({ page, request }) => {
  test.setTimeout(90_000);
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBe(true);
  await request.post(`${apiOrigin}/applications`, { data: { url: "https://jobs.example.com/acme/platform" } });

  const errors: string[] = [];
  const elsewhere: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("request", (sent) => {
    const { hostname, protocol } = new URL(sent.url());
    if (protocol.startsWith("http") && hostname !== "127.0.0.1") elsewhere.push(sent.url());
  });

  await page.goto("/interview/companion");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: "Companion" })).toHaveAttribute("aria-current", "page");
  await expect(nav.getByRole("link", { name: "Interview", exact: true })).not.toHaveAttribute("aria-current", "page");

  // Nothing starts without an application and the consent box.
  const session = page.getByRole("region", { name: "Session" });
  const start = page.getByRole("button", { name: "Start session" });
  await expect(session).toContainText("Not started");
  await expect(start).toBeDisabled();
  await page.getByRole("main").getByLabel("Application").selectOption({ label: "jobs.example.com / acme / platform" });
  const readiness = page.getByRole("list", { name: "Readiness check" });
  await expect(readiness.getByRole("listitem").filter({ hasText: "Submitted résumé" })).toContainText("Ready");
  await expect(readiness.getByRole("listitem").filter({ hasText: "Prep plan" })).toContainText("Missing");
  await expect(start).toBeDisabled();
  await page.getByRole("checkbox").check();
  await start.click();

  // Typed questions, by keyboard alone: the box has the focus, and Enter suggests.
  await expect(session).toContainText("Listening off");
  const box = page.getByRole("textbox", { name: "Question" });
  await expect(box).toBeFocused();
  await page.keyboard.type("How have you used Kafka?");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "How have you used Kafka?" })).toBeVisible();
  await expect(page.getByText("Moved the ingestion jobs from cron to Kafka consumers")).toBeVisible();
  await expect(page.getByRole("link", { name: /Résumé v3, submitted: Experience/ })).toHaveAttribute("href", "/applications/a1");
  await expect(box).toHaveValue("");

  // What only the owner can answer comes back as prompts, marked as theirs.
  await box.fill("What is your biggest weakness?");
  await box.press("Enter");
  await expect(page.getByRole("heading", { name: /^Yours to fill in/ })).toBeVisible();
  await expect(page.getByText("Where it stands now.")).toBeVisible();

  // A newer question replaces one whose answer is still on its way.
  await box.fill("A slow one about nothing");
  await box.press("Enter");
  await box.fill("Are you authorized to work here?");
  await box.press("Enter");
  await expect(page.getByText("F-1 OPT, valid to June 2028")).toBeVisible();
  await page.waitForTimeout(2_000);
  await expect(page.getByRole("heading", { name: "Are you authorized to work here?" })).toBeVisible();
  await expect(page.getByText("A slow one about nothing")).toHaveCount(0);

  // A correction replaces the question instead of adding one.
  await page.getByRole("button", { name: "Correct question" }).click();
  const correction = page.getByRole("textbox", { name: "Correct the question" });
  await expect(correction).toHaveValue("Are you authorized to work here?");
  await correction.fill("What is your favourite colour?");
  await page.getByRole("button", { name: "Suggest again" }).click();
  await expect(page.getByRole("heading", { name: "What is your favourite colour?" })).toBeVisible();
  await expect(page.getByText("Nothing in your records matches this question.")).toBeVisible();
  await expect(page.getByText("Are you authorized to work here?")).toHaveCount(0);

  await page.getByRole("button", { name: "Pause" }).click();
  await expect(session).toContainText("Paused");
  await expect(page.getByRole("button", { name: "Suggest" })).toHaveCount(0);

  // A refresh finds the paused session, and the browser holds none of its text.
  await page.reload();
  await expect(session).toContainText("Paused");
  await expect(page.getByRole("heading", { name: "What is your favourite colour?" })).toBeVisible();
  const kept = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href]));
  expect(kept).not.toMatch(/kafka|colour|authorized/i);

  await page.getByRole("button", { name: "Resume" }).click();
  await expect(session).toContainText("Listening off");
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(session).toContainText("Not saved");
  await page.getByRole("button", { name: "Save on this Mac" }).click();
  await expect(session).toContainText("Saved on this Mac.");

  // Delete takes two presses, and leaves nothing to open.
  await page.getByRole("button", { name: /^Delete now/ }).click();
  await expect(page.getByRole("button", { name: "Yes, delete it all" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Deleted. Nothing of that session is left.")).toBeVisible();
  await expect(session).toContainText("Not started");
  await expect(page.getByRole("heading", { name: "Saved on this Mac" })).toHaveCount(0);
  expect((await (await request.get(`${apiOrigin}/interview/companion/sessions`)).json()).saved).toEqual([]);

  expect(errors).toEqual([]);
  expect(elsewhere).toEqual([]);
});
