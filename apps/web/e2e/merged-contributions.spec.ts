import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;

test("merged contributions are read only on request, and a rate limit is said plainly", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__reset`);
  await request.post(`${apiOrigin}/__contributions`, {
    data: {
      contributions: [{
        repository: "northwind/parcels", url: "https://github.com/northwind/parcels/pull/9",
        title: "Add a Kafka consumer", merged_at: "2026-11-09T20:00:00Z", files_changed: 12,
      }],
      found: 1, complete: true,
    },
  });
  const reads = async () => (await (await request.get(`${apiOrigin}/__calls`)).json()).filter(
    (call: { path: string }) => call.path === "/projects/contributions",
  ).length;

  await page.goto("/resumes");
  const section = page.getByRole("region", { name: "Merged contributions" });
  await expect(section.getByText("they never back a résumé line")).toBeVisible();
  await expect(page.getByText("API on this machine only", { exact: true })).toBeVisible();
  expect(await reads()).toBe(0);

  await section.getByLabel("GitHub username for contributions").fill("wren-fixture");
  await section.getByRole("button", { name: "Read from GitHub" }).click();
  const row = section.getByRole("list", { name: "Merged pull requests" }).getByRole("listitem");
  await expect(row).toContainText("northwind/parcels");
  await expect(row).toContainText("merged Nov 9, 2026, 12 files changed");
  await expect(row.getByRole("link", { name: "Add a Kafka consumer" })).toHaveAttribute(
    "href", "https://github.com/northwind/parcels/pull/9",
  );
  await expect(section.getByText(/Read from GitHub less than an hour ago/)).toBeVisible();
  expect(await reads()).toBe(1);

  await request.post(`${apiOrigin}/__contributions`, {
    data: { status: 429, error: { code: "rate_limited", message: "GitHub's rate limit is reached, so nothing was read." } },
  });
  await section.getByRole("button", { name: "Read from GitHub" }).click();
  await expect(section.getByRole("alert")).toHaveText("GitHub's rate limit is reached, so nothing was read.");
  await expect(row).toHaveCount(0);
});
