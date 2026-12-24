import { expect, test } from "@playwright/test";

test("owner browses hidden jobs by reason and can include non-IT jobs", async ({ page, request }) => {
  const port = process.env.E2E_API_PORT ?? "18321";
  const fixtures = `http://127.0.0.1:${port}/__hidden-jobs`;
  const empty = { counts: [], jobs: [] };
  const engineer = {
    title: "Backend Software Engineer",
    company: "Acme",
    place: "Toronto, Canada",
    url: "https://example.com/jobs/backend",
    reasons: ["location Toronto, Canada is outside the search area", "posting requires a security clearance"],
    reason_kinds: ["place", "clearance"],
    it: true,
  };
  const jobs = [
    engineer,
    { ...engineer, title: "Cashier", url: "https://example.com/jobs/cashier", reason_kinds: ["place"], it: false },
    ...Array.from({ length: 50 }, (_, index) => ({
      ...engineer,
      title: `Platform Engineer ${index + 1}`,
      url: `https://example.com/jobs/platform-${index + 1}`,
      reason_kinds: ["place"],
    })),
  ];
  const counts = [
    { kind: "clearance", total: 1, only: 0 },
    { kind: "place", total: 52, only: 51 },
    { kind: "other", total: 0, only: 0 },
  ];

  try {
    expect((await request.post(fixtures, { data: { counts, jobs } })).ok()).toBeTruthy();
    await page.goto("/hidden");
    await expect(page.getByRole("heading", { name: "Hidden jobs" })).toBeVisible();
    const rows = page.getByRole("list", { name: "Hidden job reasons" }).getByRole("listitem");
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText("Outside your search area");
    await expect(rows.nth(0).getByText("52", { exact: true })).toBeVisible();
    await expect(rows.nth(0)).toContainText("51 hidden only for this");
    await expect(rows.nth(1)).toContainText("Needs a security clearance");

    await rows.nth(0).getByRole("link").click();
    await expect(page).toHaveURL(/\?kind=place$/);
    const results = page.getByRole("region", { name: "Outside your search area" });
    const posting = results.getByRole("link", { name: engineer.title });
    await expect(posting).toHaveAttribute("href", engineer.url);
    await expect(posting).toHaveAttribute("target", "jobrunner-form");
    await expect(results.getByText("Acme").first()).toBeVisible();
    await expect(results.getByText("Toronto, Canada").first()).toBeVisible();
    await expect(results.getByText("Needs a security clearance", { exact: true })).toBeVisible();
    await expect(results.getByText(engineer.reasons[0], { exact: true })).toHaveCount(0);

    const itOnly = results.getByRole("switch", { name: "IT jobs only" });
    const cashier = results.getByRole("link", { name: "Cashier" });
    await expect(itOnly).toBeChecked();
    await expect(cashier).toHaveCount(0);
    await itOnly.click();
    await expect(page).toHaveURL(/[?&]it=0(?:&|$)/);
    await expect(itOnly).not.toBeChecked();
    await expect(cashier).toBeVisible();

    const lastJob = results.getByRole("link", { name: "Platform Engineer 50", exact: true });
    await expect(lastJob).toHaveCount(0);
    await results.getByRole("link", { name: "Next" }).click();
    await expect(lastJob).toBeVisible();
    await expect(itOnly).not.toBeChecked();
    await expect(results.getByRole("link", { name: "Next" })).toHaveCount(0);
    await results.getByRole("link", { name: "Previous" }).click();
    await expect(cashier).toBeVisible();
    await itOnly.click();
    await expect(itOnly).toBeChecked();
    await expect(cashier).toHaveCount(0);

    expect((await request.post(fixtures, { data: empty })).ok()).toBeTruthy();
    await page.goto("/hidden");
    await expect(page.getByText("Nothing is hidden.", { exact: true })).toBeVisible();
  } finally {
    await request.post(fixtures, { data: empty });
  }
});
