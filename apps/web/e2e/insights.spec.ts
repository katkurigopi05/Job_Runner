import { test as base, expect, type APIRequestContext, type Page } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const SERVICE_UNAVAILABLE = /the server responded with a status of 503/;

const test = base.extend<{ runtimeErrors: string[] }>({
  runtimeErrors: [
    async ({ page }, use) => {
      const errors: string[] = [];
      page.on("pageerror", (error) => errors.push(error.message));
      page.on("console", (message) => {
        if (message.type() === "error") errors.push(message.text());
      });
      await use(errors);
      expect(errors, "browser runtime/console errors").toEqual([]);
    },
    { auto: true },
  ],
});

async function setMode(request: APIRequestContext, mode: Record<string, unknown>) {
  expect((await request.post(`${apiOrigin}/__career-insights-mode`, { data: mode })).ok()).toBeTruthy();
}

async function analyticsCalls(request: APIRequestContext) {
  const calls = (await (await request.get(`${apiOrigin}/__calls`)).json()) as {
    path: string;
    query: string;
  }[];
  return calls.filter((call) => call.path.startsWith("/analytics/"));
}

async function openInsights(page: Page) {
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Main" });
  await nav.getByRole("link", { name: "Insights", exact: true }).click();
  await expect(page).toHaveURL(/\/insights$/);
  await expect(nav.getByRole("link", { name: "Insights", exact: true })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await expect(page.getByRole("heading", { name: "Insights", level: 1 })).toBeVisible();
}

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("small sample rows show counts without percents and note the small sample", async ({ page }) => {
  await openInsights(page);

  await expect(page.getByRole("note")).toContainText("Small sample");

  const largeRow = page.getByRole("row", { name: /greenhouse/ });
  await expect(largeRow).toContainText("60%");
  await expect(largeRow).toContainText("30%");
  await expect(largeRow).toContainText("4.5 days");

  const smallRow = page.getByRole("row", { name: /lever/ });
  await expect(smallRow).toContainText("Small sample");
  await expect(smallRow).toContainText("3 of 4");
  await expect(smallRow).toContainText("1 of 4");
  await expect(smallRow).toContainText("0 of 4");
  await expect(smallRow).not.toContainText("%");
});

test("a 2-point series draws no trend line while a 3-point series does", async ({ page }) => {
  await openInsights(page);

  const backendSalary = page.locator("article[data-role-family='backend']");
  await expect(backendSalary.locator("svg polyline[data-trend-line='true']")).toHaveCount(1);
  await expect(backendSalary.locator("svg circle")).toHaveCount(3);

  const mlSalary = page.locator("article[data-role-family='ml']");
  await expect(mlSalary.locator("svg polyline")).toHaveCount(0);
  await expect(mlSalary.locator("svg path")).toHaveCount(0);
  await expect(mlSalary.locator("svg circle")).toHaveCount(2);
  await expect(mlSalary).toContainText("Fewer than 3 months");

  const pythonSkill = page.locator("article[data-skill='Python']");
  await expect(pythonSkill).toContainText("Backed by your résumé");
  await expect(pythonSkill.locator("svg polyline[data-trend-line='true']")).toHaveCount(1);
  await expect(pythonSkill.locator("svg circle")).toHaveCount(3);

  const rustSkill = page.locator("article[data-skill='Rust']");
  await expect(rustSkill).toContainText("Not on base résumé");
  await expect(rustSkill.locator("svg polyline")).toHaveCount(0);
  await expect(rustSkill.locator("svg path")).toHaveCount(0);
  await expect(rustSkill.locator("svg circle")).toHaveCount(2);
  await expect(rustSkill).toContainText("Fewer than 3 weeks");
});

test("switching the conversion group queries the new grouping and updates the table", async ({
  page,
  request,
}) => {
  await openInsights(page);
  await expect(page.getByRole("row", { name: /greenhouse/ })).toBeVisible();

  const groupSwitch = page.getByRole("group", { name: "Group conversion by" });
  const companyBtn = groupSwitch.getByRole("button", { name: "Company", exact: true });
  await companyBtn.click();
  await expect(companyBtn).toHaveAttribute("aria-pressed", "true");

  await expect(page.getByRole("row", { name: /Acme Cloud/ })).toContainText("60%");
  const betaRow = page.getByRole("row", { name: /Beta Labs/ });
  await expect(betaRow).toContainText("1 of 2");
  await expect(betaRow).not.toContainText("%");

  const roleBtn = groupSwitch.getByRole("button", { name: "Role family", exact: true });
  await roleBtn.click();
  await expect(page.getByRole("row", { name: /backend/ })).toContainText("56%");

  const conversionQueries = (await analyticsCalls(request))
    .filter((call) => call.path === "/analytics/conversion")
    .map((call) => call.query);
  expect(conversionQueries).toEqual(["?by=source", "?by=company", "?by=role"]);
});

test("shows an error alert when analytics endpoints fail and recovers on retry", async ({
  page,
  request,
  runtimeErrors,
}) => {
  await setMode(request, {
    conversionError: "Analytics database is temporarily offline",
    salaryError: "Salary store unreachable",
    skillsError: "Skill index unavailable",
  });

  await openInsights(page);

  await expect(
    page.getByRole("alert").filter({ hasText: "Analytics database is temporarily offline" }),
  ).toBeVisible();
  await expect(
    page.getByRole("alert").filter({ hasText: "Salary store unreachable" }),
  ).toBeVisible();
  await expect(
    page.getByRole("alert").filter({ hasText: "Skill index unavailable" }),
  ).toBeVisible();

  await setMode(request, {});
  const retryButtons = page.getByRole("button", { name: "Try again", exact: true });
  const count = await retryButtons.count();
  for (let i = 0; i < count; i += 1) {
    await retryButtons.first().click();
  }

  await expect(page.getByRole("row", { name: /greenhouse/ })).toBeVisible();
  await expect(page.locator("article[data-role-family='backend']")).toBeVisible();
  await expect(page.locator("article[data-skill='Python']")).toBeVisible();

  expect(runtimeErrors.length).toBeGreaterThanOrEqual(3);
  for (const err of runtimeErrors) {
    expect(err).toMatch(SERVICE_UNAVAILABLE);
  }
  runtimeErrors.length = 0;
});

test("shows empty states when no analytics records exist yet", async ({ page, request }) => {
  await setMode(request, { empty: true });
  await openInsights(page);

  await expect(page.getByText("No applications yet to measure conversion by source.")).toBeVisible();
  await expect(page.getByText("No posted salary ranges recorded yet.")).toBeVisible();
  await expect(page.getByText("No weekly skill trends recorded yet.")).toBeVisible();
});
