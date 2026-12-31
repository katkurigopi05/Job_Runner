// A job already stored here fills the studio by itself. Fictional data only.
import { expect, test } from "./silent";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const TITLE = "Software Engineer, Agent Tools";
const TEXT = "Requirements: Python and Kubernetes.";

test.beforeEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});

test("a match opens the studio with its saved description, and the save names the job", async ({ page, request }) => {
  await page.goto("/matches");
  await page.getByRole("link", { name: "Rewrite résumé", exact: true }).click();
  await expect(page.getByLabel("The job description")).toHaveValue(TEXT);
  await expect(page.getByText(TITLE)).toBeVisible();
  await expect(page.getByText(/at Example Labs/)).toBeVisible();

  await page.getByRole("button", { name: /Synthesize draft/ }).click();
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Saved as v2.")).toBeVisible();
  const calls: { path: string; body: { posting_id?: string; job_title?: string } }[] =
    await (await request.get(`${apiOrigin}/__calls`)).json();
  expect(calls.find((call) => call.path === "/resumes/synthesize")?.body.job_title).toBe(TITLE);
  expect(calls.find((call) => call.path === "/resumes/synthesize/save")?.body.posting_id).toBe("synthetic-posting");
});

test("a job can be found from the studio, and let go again", async ({ page }) => {
  await page.goto("/resumes/studio");
  await expect(page.getByLabel("Paste the job description")).toHaveValue("");
  await page.getByLabel("Find one of your matches").fill("no-such-role");
  await page.getByRole("button", { name: "Find", exact: true }).click();
  await expect(page.getByText(/No match found/)).toBeVisible();

  await page.getByLabel("Find one of your matches").fill("agent");
  await page.getByRole("button", { name: "Find", exact: true }).click();
  await page.getByRole("button", { name: new RegExp(TITLE) }).click();
  await expect(page.getByLabel("The job description")).toHaveValue(TEXT);

  await page.getByRole("button", { name: "Choose another job" }).click();
  await expect(page.getByLabel("Paste the job description")).toHaveValue("");
});

test("a job whose text was never read says so", async ({ page }) => {
  await page.route("**/api/postings/*/description", (route) =>
    route.fulfill({ json: { posting_id: "synthetic-posting", title: TITLE, company: null, description: null } }),
  );
  await page.goto("/resumes/studio");
  await page.getByLabel("Find one of your matches").fill("agent");
  await page.getByRole("button", { name: "Find", exact: true }).click();
  await page.getByRole("button", { name: new RegExp(TITLE) }).click();
  await expect(page.getByText(/description was never saved/)).toBeVisible();
  await expect(page.getByLabel("Paste the job description")).toHaveValue("");
});
