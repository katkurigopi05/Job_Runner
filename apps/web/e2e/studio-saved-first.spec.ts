// A slow live refresh must never replace what the owner did while it ran.
// Fictional data only; the live response is held open by the route below.
import { expect, test, type Page } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const SAVED = "Kept a Python service running.";
const LIVE = "Kept a Python and Kubernetes service running.";
const EDIT = "Ran the Python service alone for a year.";

type Sent = { live_projects: boolean; use_model: boolean; job_description: string };

const project = (id: number, name: string) => ({
  id: `00000000-0000-4000-8600-00000000000${id}`, name, url: `https://github.com/owner/${name}`,
  description: "A Python service.", language: "Python", is_fork: false, is_archived: false,
  is_private: false, include: null, pinned: false, pushed_at: null, dependency_technologies: [],
  resume_entry: null, resume_listed: true,
});

const chosen = {
  id: project(1, "alpha").id, name: "alpha", is_private: false, score: 1, matched_terms: ["Python"],
  chosen: true, held_back: "", original_description: "A Python service.",
  tailored_description: "A Python service.", rewrite_status: "kept", rewrite_reason: null,
};

/** Answers saved requests at once and holds each live one, or with `holdSaved` each saved one, until `release`. */
async function studio(page: Page, live: { status?: number; state?: string; holdSaved?: boolean; also?: string } = {}) {
  const sent: Sent[] = [];
  let release = () => {};
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/resumes/synthesize", async (route) => {
    const body = route.request().postDataJSON() as Sent;
    sent.push(body);
    const isLive = body.live_projects || body.use_model;
    const answer = await (await route.fetch()).json();
    if (isLive !== Boolean(live.holdSaved)) await gate;
    if (isLive && live.status) {
      await route.fulfill({ status: live.status, json: { error: { code: "invalid_request", message: "Live GitHub checking failed." } } }).catch(() => {});
      return;
    }
    const texts = [isLive ? LIVE : SAVED, ...(live.also ? [live.also] : [])];
    await route.fulfill({ json: {
      ...answer,
      sections: { experience: texts },
      projects: [chosen],
      lines: { experience: texts.map((text) => ({ text, origin: "resume", label: "", original: null })) },
      project_evidence: isLive ? "Checked 2 of 2." : "Imported GitHub metadata.",
      evidence_state: isLive ? (live.state ?? "checked") : "saved",
      evidence_saved_at: isLive ? null : new Date(Date.now() - 3 * 86_400_000).toISOString(),
    } }).catch(() => {}); // The page cancelled it.
  });
  await page.goto("/resumes/studio");
  await page.getByLabel("Paste the job description").fill("Requirements: Python and Kubernetes.");
  return { sent, release };
}

const line = (page: Page, text: string) => page.locator("li p").filter({ hasText: text }).first();
const start = (page: Page) => page.getByRole("button", { name: /Synthesize draft/ }).click();

test.beforeEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
  await request.post(`${apiOrigin}/__studio-projects`, { data: [project(1, "alpha"), project(2, "beta")] });
});

// A test may end while the live answer is still being read.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

test("shows the saved draft first, then the checked one", async ({ page }) => {
  const { sent, release } = await studio(page);
  await expect(page.getByText(/api\.github\.com/)).toBeVisible();
  await start(page);
  await expect(line(page, SAVED)).toBeVisible();
  await expect(page.getByText(/synced 3 days ago/)).toBeVisible();
  await expect(page.getByText(/Checking/)).toBeVisible();
  release();
  await expect(line(page, LIVE)).toBeVisible();
  await expect(page.getByText(/Checked live for this draft/)).toBeVisible();
  expect(sent.map((body) => body.live_projects)).toEqual([false, true]);
});

test("the plan sits above the draft and says what is and is not in the résumé", async ({ page }) => {
  await page.route("**/api/resumes/synthesize", async (route) => {
    const answer = await (await route.fetch()).json();
    await route.fulfill({ json: {
      ...answer,
      sections: { experience: [SAVED] },
      lines: { experience: [{ text: SAVED, origin: "resume", label: "", original: null }] },
      plan: {
        role: "data engineer",
        projects: [{ name: "Parcel Stream", serves: ["Kafka"], source: { kind: "resume_entry", ref: "projects:1", excerpt: "x" } }],
        top_needs: [
          { term: "Python", required: true, status: "covered", sources: [{ kind: "resume_entry", ref: "experience:0", excerpt: SAVED }], or_any: [] },
          { term: "Kubernetes", required: true, status: "gap", sources: [], or_any: ["Nomad"] },
        ],
        lead_with: [{ line_id: "experience:0", section: "experience", text: SAVED, serves: ["Python"] }],
        concerns: ["No link to your work was found"],
        gaps: ["The posting requires any one of Kubernetes or Nomad. Your résumé says none of them."],
        unknowns: ["The posting names these without asking for them: Go"],
      },
    } });
  });
  await page.goto("/resumes/studio");
  await page.getByLabel("Paste the job description").fill("Requirements: Python and Kubernetes.");
  await page.getByRole("checkbox", { name: /Check current public GitHub projects/ }).uncheck();
  await start(page);
  const plan = page.getByRole("region", { name: "What this job most asks for" });
  await expect(plan.getByText("you have this in Experience")).toBeVisible();
  await expect(plan.getByText("not in your résumé")).toBeVisible();
  await expect(plan.getByText("Kind of role: data engineer")).toBeVisible();
  await expect(plan.getByRole("listitem").filter({ hasText: "Parcel Stream" })).toContainText("Kafka");
  await expect(plan.getByText("Kubernetes or Nomad", { exact: true })).toBeVisible();
  await expect(plan.getByRole("heading", { name: "What a recruiter may ask about" })).toBeVisible();
  await expect(plan.getByText("No link to your work was found")).toBeVisible();
  await expect(plan.getByRole("listitem").filter({ hasText: SAVED }).last()).toContainText("Python");
  await expect(plan.getByText(/without asking for them: Go/)).toBeVisible();
  const draft = page.getByRole("heading", { name: "The draft, line by line" });
  expect((await plan.boundingBox())!.y).toBeLessThan((await draft.boundingBox())!.y);
});

test("an edited bullet survives the refresh until the owner takes the new draft", async ({ page }) => {
  const { release } = await studio(page);
  await start(page);
  await page.getByRole("button", { name: `Edit: ${SAVED}` }).click();
  // Still typing when the answer lands: unsaved text counts as an edit.
  await page.getByLabel("Edit line").fill(EDIT);
  release();
  const take = page.getByRole("button", { name: /Use the new draft/ });
  await expect(take).toBeVisible();
  await expect(page.getByLabel("Edit line")).toHaveValue(EDIT);
  await page.getByRole("button", { name: "Keep this edit" }).click();
  await expect(line(page, EDIT)).toBeVisible();
  await take.click();
  await expect(line(page, LIVE)).toBeVisible();
});

for (const [what, change] of [
  ["job text", (page: Page) => page.getByLabel("Paste the job description").fill("Requirements: Go.")],
  ["chosen projects", (page: Page) => page.getByRole("checkbox", { name: "beta" }).check()],
] as const) {
  test(`a refresh for an older ${what} is not applied`, async ({ page }) => {
    const { release } = await studio(page);
    await start(page);
    await expect(line(page, SAVED)).toBeVisible();
    await change(page);
    release();
    await expect(page.getByText(/You changed the job or your choices/)).toBeVisible();
    await expect(line(page, SAVED)).toBeVisible();
    await expect(line(page, LIVE)).toHaveCount(0);
    if (what === "job text") await expect(page.getByLabel("Paste the job description")).toHaveValue("Requirements: Go.");
    else await expect(page.getByRole("checkbox", { name: "beta" })).toBeChecked();
  });
}

test("a newer version is not called the base because the one before it is", async ({ page }) => {
  await studio(page, { holdSaved: false });
  let version = 1;
  await page.route("**/api/resumes/synthesize/save", async (route) => {
    const answer = await (await route.fetch()).json();
    version += 1;
    await route.fulfill({ json: { ...answer, resume: { ...answer.resume, id: `00000000-0000-4000-8000-00000000009${version}`, version } } });
  });
  await page.route("**/api/resumes/*/set-base?**", (route) => route.fulfill({ json: {} }));
  await page.getByRole("checkbox", { name: /Check current public GitHub projects/ }).uncheck();
  await start(page);
  const save = page.getByRole("button", { name: "Save as a new version" });
  const make = page.getByRole("button", { name: "Make it the profile's base" });
  await save.click();
  await make.click();
  await expect(page.getByRole("button", { name: "Now the profile's base" })).toBeDisabled();
  await save.click();
  await expect(make).toBeEnabled();
});

test("cancel and a failed check both keep the saved draft, never marked checked", async ({ page }) => {
  const { release } = await studio(page, { status: 400 });
  await start(page);
  await expect(line(page, SAVED)).toBeVisible();
  await page.getByRole("button", { name: "Cancel check" }).click();
  await expect(page.getByText(/Cancelled/)).toBeVisible();
  release();
  await start(page);
  await expect(page.getByRole("alert").filter({ hasText: "Live GitHub checking failed." })).toBeVisible();
  await expect(line(page, SAVED)).toBeVisible();
  await expect(page.getByText(/Checked live for this draft/)).toHaveCount(0);
});

test("text typed in an open line survives a save and a new run", async ({ page }) => {
  const { sent } = await studio(page);
  await start(page);
  await page.getByRole("button", { name: `Edit: ${SAVED}` }).click();
  await page.getByLabel("Edit line").fill(EDIT);
  await page.getByRole("button", { name: "Cancel check" }).click();
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Saved as v2.")).toBeVisible();
  await page.getByRole("checkbox", { name: /Check current public GitHub projects/ }).uncheck();
  await page.getByLabel("Paste the job description").fill("Requirements: Go.");
  await start(page);
  await expect(page.getByRole("button", { name: /Use the new draft/ })).toBeVisible();
  await expect(page.getByLabel("Edit line")).toHaveValue(EDIT);
  expect(sent).toHaveLength(3);
});

test("removing a line keeps the text being typed in the line below it", async ({ page }) => {
  const below = "Wrote the on-call guide.";
  await studio(page, { also: below });
  await start(page);
  await page.getByRole("button", { name: `Edit: ${below}` }).click();
  await page.getByLabel("Edit line").fill(EDIT);
  await page.getByRole("button", { name: `Remove: ${SAVED}` }).click();
  await expect(line(page, SAVED)).toHaveCount(0);
  await expect(page.getByLabel("Edit line")).toHaveValue(EDIT);
});

test("a saved version with nothing left open makes way for the next draft", async ({ page }) => {
  const { release } = await studio(page);
  await start(page);
  await page.getByRole("button", { name: `Edit: ${SAVED}` }).click();
  await page.getByLabel("Edit line").fill(EDIT);
  await page.getByRole("button", { name: "Keep this edit" }).click();
  await page.getByRole("button", { name: "Cancel check" }).click();
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Saved as v2.")).toBeVisible();
  release();
  await start(page);
  await expect(line(page, LIVE)).toBeVisible();
  await expect(page.getByText("Saved as v2.")).toHaveCount(0);
});

test("the save says it contacts GitHub, whatever is ticked now", async ({ page }) => {
  const { release } = await studio(page);
  const notice = page.getByRole("region", { name: "Save", exact: true }).getByText(/api\.github\.com/);
  await start(page);
  await expect(line(page, SAVED)).toBeVisible();
  await expect(notice).toHaveCount(0);
  release();
  await expect(line(page, LIVE)).toBeVisible();
  await expect(notice).toBeVisible();
  await page.getByRole("checkbox", { name: /Check current public GitHub projects/ }).uncheck();
  await expect(notice).toBeVisible();
});

test("choices changed away and back stop the run before anything is sent", async ({ page }) => {
  const { sent, release } = await studio(page, { holdSaved: true });
  await start(page);
  await expect(page.getByText("Drafting from saved evidence…")).toBeVisible();
  await page.getByRole("checkbox", { name: "beta" }).check();
  await page.getByRole("checkbox", { name: "beta" }).uncheck();
  await expect(page.getByRole("button", { name: /Synthesize draft/ })).toBeEnabled();
  release();
  await expect(page.getByText(/You changed the job or your choices/)).toBeVisible();
  expect(sent.map((body) => body.live_projects)).toEqual([false]);
});
