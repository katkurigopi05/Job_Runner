import { expect, test } from "@playwright/test";

test("owner selects a company, reloads a pending edit, and retries a rejected link", async ({ page }) => {
  const active = "https://jobs.lever.co/acme";
  const replacement = "https://job-boards.greenhouse.io/acme";
  const companies = [
    { id: "1", name: "Acme", domain: "other.example", careers_url: null },
    { id: "2", name: "Acme", domain: "acme.com", careers_url: active },
  ];
  let attempt = 0;
  let outcome: "pending" | "failed" | "verified" = "pending";
  let candidate = "";
  const company = () => ({
    ...companies[1],
    careers_url: outcome === "verified" ? replacement : active,
    correction: attempt ? {
      id: String(attempt),
      candidate_url: candidate,
      status: outcome,
      error: outcome === "failed" ? { code: "invalid_state", message: "<strong>Use the official careers page.</strong>" } : null,
    } : null,
  });
  await page.route(/\/api\/companies(?:\?.*)?$/, (route) =>
    route.fulfill({ json: { items: companies, next_offset: null } }),
  );
  await page.route("**/api/companies/2", (route) => route.fulfill({ json: company() }));
  await page.route("**/api/companies/2/careers-url", async (route) => {
    candidate = route.request().postDataJSON().careers_url;
    attempt += 1;
    outcome = "pending";
    await route.fulfill({ status: 202, json: company() });
  });

  await page.goto("/companies");
  await page.getByRole("button", { name: "Acme · acme.com", exact: true }).click();
  await expect(page.getByRole("link", { name: active })).toBeVisible();
  const url = page.getByLabel("New careers URL");
  await url.fill("https://acme.com/broken");
  await page.getByRole("button", { name: "Verify link" }).click();
  await expect(page.getByText("Verification pending")).toBeVisible();
  await page.reload();
  await expect(url).toBeDisabled();
  await expect(page.getByText("Proposed careers URL https://acme.com/broken")).toBeVisible();

  outcome = "failed";
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("Use the official careers page.");
  await expect(page.getByRole("link", { name: active })).toBeVisible();
  await url.fill("https://acme.com/careers");
  await page.getByRole("button", { name: "Verify link" }).click();
  await expect(page.getByText("Verification pending")).toBeVisible();

  outcome = "verified";
  await expect(page.getByRole("link", { name: replacement })).toBeVisible();
  await expect(url).toBeEnabled();
  expect(attempt).toBe(2);
});

test("a non-JSON search error replaces the loading message", async ({ page }) => {
  await page.route(/\/api\/companies(?:\?.*)?$/, (route) =>
    route.fulfill({ status: 502, contentType: "text/html", body: "<h1>Upstream error</h1>" }),
  );

  await page.goto("/companies");
  const search = page.getByRole("region", { name: "Company search" });
  await expect(search.getByRole("alert")).toHaveText(/\S/);
  await expect(search.getByText("Loading companies…")).toHaveCount(0);
  await expect(search.getByText("Upstream error")).toHaveCount(0);
});

test("an empty company error replaces the editor loading message", async ({ page }) => {
  await page.route(/\/api\/companies(?:\?.*)?$/, (route) =>
    route.fulfill({ json: { items: [], next_offset: null } }),
  );
  await page.route("**/api/companies/2%2Fdetails", (route) =>
    route.fulfill({ status: 422, json: { error: { code: "invalid_state", message: "" } } }),
  );

  await page.goto("/companies?company=2%2Fdetails");
  await expect(page.getByRole("main").getByRole("alert")).toContainText("HTTP 422");
  await expect(page.getByText("Loading company…")).toHaveCount(0);
});
