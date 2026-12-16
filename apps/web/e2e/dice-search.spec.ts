import { expect, test } from "@playwright/test";

test("Dice searches on demand and keeps submitted filters when paging", async ({ page }) => {
  const requests: Record<string, unknown>[] = [];
  const posting = "https://www.dice.com/job-detail/example";

  await page.route("**/api/postings/dice/search", (route) => {
    const body = route.request().postDataJSON();
    requests.push(body);
    return route.fulfill({ json: {
      jobs: [{
        id: `job-${body.page}`,
        title: body.page === 1 ? "Data Engineer" : "Analytics Engineer",
        company: "Example",
        location: "San Jose, CA",
        workplace_types: ["Hybrid"],
        employment: "Full Time",
        salary: null,
        posted_date: "2026-12-14",
        posting_url: posting,
        apply_url: null,
      }],
      page: body.page,
      has_more: body.page === 1,
      total: 21,
    } });
  });

  await page.goto("/matches");
  const panel = page.locator("details").filter({ has: page.getByText("Search Dice", { exact: true }) }).first();
  const submit = panel.getByRole("button", { name: "Search Dice" });
  await expect(submit).toBeHidden();
  await panel.locator("summary").click();
  await expect(submit).toBeVisible();
  expect(requests).toHaveLength(0);

  await panel.getByLabel("Job title or keyword").fill("data engineer");
  await panel.getByLabel("Location").fill("San Jose, CA");
  await panel.getByLabel("Workplace").selectOption("Hybrid");
  await panel.getByLabel("Employment type").selectOption("FULLTIME");
  await panel.getByLabel("Posted within").selectOption("SEVEN");
  await panel.getByLabel("Willing to sponsor only").check();
  await submit.click();

  await expect(panel.getByText("Data Engineer", { exact: true })).toBeVisible();
  const link = panel.getByRole("link", { name: "View on Dice" });
  await expect(link).toHaveAttribute("href", posting);
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  const submitted = {
    keyword: "data engineer", location: "San Jose, CA", workplace: "Hybrid",
    employment: "FULLTIME", posted_date: "SEVEN", willing_to_sponsor: true,
  };

  await panel.getByLabel("Job title or keyword").fill("unsent edit");
  await panel.getByRole("button", { name: "Next" }).click();
  await expect(panel.getByText("Analytics Engineer", { exact: true })).toBeVisible();
  await expect(panel.getByText("Page 2")).toBeVisible();
  await expect(panel.getByRole("button", { name: "Next" })).toBeDisabled();
  expect(requests).toEqual([{ ...submitted, page: 1 }, { ...submitted, page: 2 }]);
});
