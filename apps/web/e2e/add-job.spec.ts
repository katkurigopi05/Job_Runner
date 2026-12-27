import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;

test.afterEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});

test("a job is added by hand, with errors beside the fields", async ({ page }) => {
  const sent: Record<string, unknown>[] = [];
  const outside = "Saved. Your saved search settings keep it out of your matches: location 'Austin, TX' is on-site outside California.";
  await page.route("**/api/postings/manual", (route) => {
    sent.push(route.request().postDataJSON());
    return sent.length === 1
      ? route.fulfill({
        status: 400,
        json: { error: { code: "invalid_request", message: "url: Value error, enter a full web address" } },
      })
      : route.fulfill({ json: { disposition: "created", message: outside } });
  });

  await page.goto("/matches");
  const panel = page.locator("details").filter({ has: page.getByText("Add a job", { exact: true }) }).first();
  await panel.locator("summary").click();
  const save = panel.getByRole("button", { name: "Save job" });
  const link = panel.getByLabel("Link to the job");
  const description = panel.getByLabel("Job description");

  await save.click();
  await expect(link).toBeFocused();
  await expect(link).toHaveAccessibleDescription("Paste the link to the job.");
  await expect(panel.getByLabel("Job title")).toHaveAccessibleDescription("Enter the job title.");
  await expect(panel.getByLabel("Company")).toHaveAccessibleDescription("Enter the company name.");
  await expect(panel.getByLabel("Location")).toHaveAccessibleDescription("Enter the location, or Remote, US.");
  await expect(description).toHaveAccessibleDescription("Paste the job description.");

  const job = {
    url: "https://careers.example.com/jobs/42",
    title: "Data Engineer",
    company: "Example",
    location: "Austin, TX",
    description: "Build data pipelines.",
  };
  await link.fill("ftp://careers.example.com");
  await panel.getByLabel("Job title").fill(job.title);
  await panel.getByLabel("Company").fill(job.company);
  await panel.getByLabel("Location").fill(job.location);
  await description.fill(job.description);
  await save.click();
  const badLink = "Enter a full web address that starts with http:// or https://.";
  await expect(link).toHaveAccessibleDescription(badLink);
  await expect(description).not.toHaveAttribute("aria-invalid");
  expect(sent).toHaveLength(0);

  await link.fill(job.url);
  await save.click();
  await expect(link).toHaveAccessibleDescription(badLink);
  await expect(description).toHaveValue(job.description);

  await save.click();
  await expect(panel.getByRole("status")).toHaveText(outside);
  await expect(link).toHaveValue("");
  expect(sent).toEqual([job, job]);
});

test("the matches card shows the company the owner typed", async ({ page, request }) => {
  const card = page.locator("li").filter({ has: page.getByRole("heading", { name: "Software Engineer, Agent Tools" }) }).first();

  await page.goto("/matches");
  await expect(card).toContainText("Remote, US · greenhouse");
  await expect(card).not.toContainText("Typed Name");

  await request.post(`${apiOrigin}/__match-company`, { data: { company: "Typed Name" } });
  await page.reload();
  await expect(card).toContainText("Typed Name · Remote, US · greenhouse");
});
