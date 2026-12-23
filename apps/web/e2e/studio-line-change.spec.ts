// One line of a draft changed at a time. Fictional data and a scripted answer.
import { expect, test, type Page, type Route } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const HEADING = "Engineer, Northwind Freight  2022 - 2024";
const LINE = "Built a parcel scanner in Python.";
const OTHER = "Wrote the on-call guide.";
const BETTER = "Wrote a parcel scanner in Python.";
const TYPED = "Ran the night shift alone.";

type Asked = { model_provider: string; ask: { line_id: string; current: string; action: string; instruction: string }; rewrite: unknown };
type Saved = { sections: Record<string, string[]>; line_edits: unknown[]; owner_edits: string[]; job_description?: string; layout: string | null };

const proposal = (changes: object = {}) => ({
  line_id: "experience:1", original: LINE, current: LINE, proposed: BETTER,
  reason: "It says the same facts as your own line.",
  sources: [{ kind: "resume_entry", ref: "experience:1", excerpt: LINE }],
  unsupported: [], lost: [], sent_to: ["gemini", "ollama"], guard: "on", ...changes,
});

async function studio(page: Page, answer: (route: Route) => Promise<void>) {
  const asked: Asked[] = [];
  const saved: Saved[] = [];
  await page.route("**/api/resumes/synthesize", async (route) => {
    const draft = await (await route.fetch()).json();
    const row = (text: string, line_id: string | null) => ({ text, origin: "resume", label: "", original: null, line_id });
    await route.fulfill({ json: {
      ...draft,
      sections: { experience: [HEADING, LINE, OTHER], skills: ["Python"] },
      lines: {
        experience: [row(HEADING, null), row(LINE, "experience:1"), row(OTHER, "experience:2")],
        skills: [row("Python", null)],
      },
    } });
  });
  await page.route("**/api/resumes/synthesize/line", async (route) => {
    asked.push(route.request().postDataJSON() as Asked);
    await answer(route).catch(() => {}); // The page dropped it.
  });
  await page.route("**/api/resumes/synthesize/save", async (route) => {
    saved.push(route.request().postDataJSON() as Saved);
    await route.continue();
  });
  await page.goto("/resumes/studio");
  await page.getByLabel("Paste the job description").fill("Requirements: Python.");
  await page.getByRole("checkbox", { name: /Check current public GitHub projects/ }).uncheck();
  await page.getByRole("button", { name: /Synthesize draft/ }).click();
  await expect(open(page)).toBeVisible();
  return { asked, saved };
}

const scripted = (changes: object = {}) => (route: Route) => route.fulfill({ json: proposal(changes) });
const open = (page: Page, text = LINE) => page.getByRole("button", { name: `Change this line: ${text}` });
const panel = (page: Page) => page.getByRole("group", { name: "Change this line" });
const send = (page: Page) => panel(page).getByRole("button", { name: /Ask/ });
const menu = (page: Page) => panel(page).getByRole("combobox", { name: "Writing model" });
const undo = (page: Page, text: string) => page.getByRole("button", { name: `Undo the change to this line: ${text}` });
const draftLine = (page: Page, text: string) => page.locator("li p").filter({ hasText: text }).first();

test.beforeEach(async ({ request }) => {
  await request.post(`${apiOrigin}/__reset`);
});

test("by keyboard: ask, read the answer, use it, and only then save it", async ({ page }) => {
  const { asked, saved } = await studio(page, scripted());
  await expect(open(page, HEADING)).toHaveCount(0);
  await expect(open(page, "Python")).toHaveCount(0);
  await open(page).focus();
  await page.keyboard.press("Enter");
  await expect(open(page)).toHaveAttribute("aria-expanded", "true");
  await expect(panel(page).getByRole("radio")).toHaveCount(5);
  await expect(panel(page).getByText(/go to your Kaggle GPU/)).toBeVisible();
  await expect(send(page)).toHaveAccessibleDescription(/go to your Kaggle GPU/);
  expect(asked).toHaveLength(0);

  await page.keyboard.press("Tab");
  await page.keyboard.press("ArrowRight");
  await expect(panel(page).getByRole("radio", { name: "Shorter" })).toBeChecked();
  await page.keyboard.press("Tab");
  await page.keyboard.type("keep Python");
  await page.keyboard.press("Tab");
  await expect(menu(page)).toBeFocused();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(panel(page).getByRole("heading", { name: "A proposed change" })).toBeFocused();
  await expect(panel(page)).toContainText(BETTER);
  await expect(panel(page)).toContainText("It says the same facts as your own line.");
  await expect(panel(page)).toContainText(`Experience: “${LINE}”`);
  await expect(panel(page)).toContainText("This line was sent to gemini, then ollama.");
  await expect(panel(page).getByText(/Unverified/)).toHaveCount(0);
  expect(asked[0]).toMatchObject({ ask: { line_id: "experience:1", current: LINE, action: "shorter", instruction: "keep Python" }, rewrite: null });

  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(open(page, BETTER)).toBeFocused();
  await expect(draftLine(page, OTHER)).toBeVisible();
  expect(saved).toHaveLength(0);
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Saved as v2.")).toBeVisible();
  expect(saved[0].sections.experience).toEqual([HEADING, BETTER, OTHER]);
  expect(saved[0].line_edits).toEqual([{ line_id: "experience:1", original: LINE, tailored: BETTER }]);
  expect(saved[0].owner_edits).toEqual([]);
  expect(saved[0].job_description).toBe("Requirements: Python.");
});

test("keep mine leaves the line, and an unverified claim says so", async ({ page }) => {
  await studio(page, scripted({ unsupported: ["names 'kafka'; this entry does not"] }));
  await open(page).click();
  await send(page).click();
  await expect(panel(page).getByText(/Unverified/)).toBeVisible();
  await expect(panel(page)).toContainText("names 'kafka'");
  await panel(page).getByRole("button", { name: "Keep mine" }).click();
  await expect(panel(page)).toHaveCount(0);
  await expect(open(page)).toBeFocused();
  await expect(draftLine(page, LINE)).toBeVisible();
});

test("a changed line can be changed again, or put back", async ({ page }) => {
  const { asked } = await studio(page, scripted());
  await open(page).click();
  await send(page).click();
  await panel(page).getByRole("button", { name: "Use this line" }).click();
  await open(page, BETTER).click();
  await send(page).click();
  await expect.poll(() => asked.length).toBe(2);
  expect(asked[1]).toMatchObject({ ask: { current: BETTER }, rewrite: { original: LINE, tailored: BETTER } });
  // The script still answers for the first wording.
  await expect(panel(page).getByRole("status")).toContainText("the answer was not used");
  await page.getByRole("button", { name: `Restore original: ${LINE}` }).click();
  await expect(open(page)).toBeVisible();
});

test("the panel has its own writing model, which the page's request does not follow", async ({ page }) => {
  const { asked } = await studio(page, scripted());
  await open(page).click();
  await expect(menu(page)).toHaveValue("kaggle");
  await expect(menu(page).getByRole("option")).toHaveText([/Kaggle GPU/, "Configured tailoring model"]);
  await menu(page).selectOption("configured");
  await expect(send(page)).toHaveAccessibleDescription(/may be a cloud service/);
  await send(page).click();
  await expect.poll(() => asked[0]?.model_provider).toBe("configured");
  await panel(page).getByRole("button", { name: "Keep mine" }).click();
  await open(page, OTHER).click();
  await expect(menu(page)).toHaveValue("configured");
  await page.getByRole("checkbox", { name: /revise supported résumé bullets/ }).check();
  await expect(page.getByRole("combobox", { name: "Writing model" }).first()).toHaveValue("kaggle");
});

test("undo, by keyboard, goes back one change at a time and none of it is saved", async ({ page }) => {
  const again = "Made a parcel scanner in Python.";
  const answers = [{}, { current: BETTER, proposed: again }];
  const { saved } = await studio(page, (route) => route.fulfill({ json: proposal(answers.shift()) }));
  for (const text of [LINE, BETTER]) {
    await expect(undo(page, LINE)).toHaveCount(0);
    await open(page, text).click();
    await send(page).click();
    await panel(page).getByRole("button", { name: "Use this line" }).click();
  }
  await expect(open(page, again)).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(undo(page, again)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(open(page, BETTER)).toBeFocused();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(open(page)).toBeFocused();
  await expect(page.getByRole("button", { name: /^Undo/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Saved as v2.")).toBeVisible();
  expect(saved[0].sections.experience).toEqual([HEADING, LINE, OTHER]);
  expect(saved[0]).toMatchObject({ line_edits: [], owner_edits: [] });
});

for (const [what, answer, says] of [
  ["no safe change", scripted({ proposed: null, reason: "No safe change was found: drops 'Python'." }), /No safe change was found.*sent to gemini/],
  ["a stale line", (route: Route) => route.fulfill({ status: 409, json: { error: { code: "invalid_state", message: "This line has changed since the preview. Generate a new one." } } }), /has changed since the preview/],
  ["a provider failure", scripted({ proposed: null, sent_to: [], reason: "The model could not be used. Your line stays as it is." }), /could not be used.*not sent to any model/],
  ["a lost connection", (route: Route) => route.abort(), /stays as it is/],
] as const) {
  test(`${what} is a plain sentence and the line stays`, async ({ page }) => {
    await studio(page, answer);
    await open(page).click();
    await send(page).click();
    await expect(panel(page).getByRole("status")).toContainText(says);
    await expect(draftLine(page, LINE)).toBeVisible();
    await expect(send(page)).toHaveText("Ask for a change");
  });
}

test("two quick clicks send one request, and an empty note for a note action sends none", async ({ page }) => {
  let release = () => {};
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const { asked } = await studio(page, async (route) => { await gate; await scripted()(route); });
  await open(page).click();
  await panel(page).getByRole("radio", { name: "What my note says" }).check();
  await send(page).click();
  await expect(panel(page).getByRole("status")).toContainText("Nothing was sent");
  expect(asked).toHaveLength(0);
  await panel(page).getByRole("radio", { name: "Clearer" }).check();
  await send(page).evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
  await expect(send(page)).toHaveText("Asking…");
  release();
  await expect(panel(page)).toContainText(BETTER);
  expect(asked).toHaveLength(1);
});

test("an answer for a line typed over meanwhile is dropped, and a typed line has no button", async ({ page }) => {
  let release = () => {};
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const { asked, saved } = await studio(page, async (route) => { await gate; await scripted()(route); });
  await open(page).click();
  await send(page).click();
  await expect.poll(() => asked.length).toBe(1);
  await page.getByRole("button", { name: `Edit: ${LINE}` }).click();
  await page.getByLabel("Edit line").fill(TYPED);
  await page.getByRole("button", { name: "Keep this edit" }).click();
  release();
  await expect(draftLine(page, TYPED)).toBeVisible();
  await expect(open(page, TYPED)).toHaveCount(0);
  await expect(page.getByText(/You typed this line/)).toBeVisible();
  await expect(page.getByText(BETTER)).toHaveCount(0);
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Saved as v2.")).toBeVisible();
  expect(saved[0]).toMatchObject({ line_edits: [], owner_edits: [TYPED] });
});

test("editorial mode is off until it is ticked, and its lines save as line changes", async ({ page }) => {
  const sent: Record<string, unknown>[] = [];
  const { saved } = await studio(page, scripted());
  await page.route("**/api/resumes/synthesize", async (route) => {
    const body = route.request().postDataJSON() as Record<string, unknown>;
    sent.push(body);
    const draft = await (await route.fetch()).json();
    const isOn = body.editorial === true;
    const text = isOn ? BETTER : LINE;
    await route.fulfill({ json: {
      ...draft, tailored_by: isOn ? "kaggle" : null, calls: isOn ? 1 : 0,
      sections: { experience: [text] },
      lines: { experience: [{ text, origin: isOn ? "rewrite" : "resume", label: "", original: isOn ? LINE : null, line_id: "experience:1" }] },
      bullets: isOn ? [{ ref: "experience:1", original: LINE, tailored: BETTER, status: "edited", reason: null, targets: [] }] : [],
    } });
  });
  const mode = page.getByRole("checkbox", { name: /Improve wording even when no keyword is missing/ });
  await expect(mode).not.toBeChecked();
  await page.getByRole("button", { name: /Synthesize draft/ }).click();
  await expect.poll(() => sent.length).toBe(1);
  for (const key of ["editorial", "writing_sample", "locked_sections"]) expect(sent[0]).not.toHaveProperty(key);
  await expect(page.getByLabel(/A sample of your writing/)).toHaveCount(0);

  await mode.focus();
  await page.keyboard.press("Space");
  await page.getByLabel(/A sample of your writing/).fill("Plain and short.");
  await expect(page.getByLabel(/A sample of your writing/)).toHaveAccessibleDescription(/sent to the writing model you choose/);
  await page.getByRole("group", { name: "Never send these to a model" }).getByRole("checkbox", { name: "Projects" }).check();
  await expect(page.getByText(/Up to 8 résumé bullets to reword.*writing sample/)).toBeVisible();
  await page.getByRole("button", { name: /Synthesize draft/ }).click();
  await expect(open(page, BETTER)).toBeVisible();
  expect(sent.at(-1)).toMatchObject({ editorial: true, writing_sample: "Plain and short.", locked_sections: ["projects"], use_model: false });
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Saved as v2.")).toBeVisible();
  expect(saved[0]).toMatchObject({ line_edits: [{ line_id: "experience:1", original: LINE, tailored: BETTER }], rewrites: [], owner_edits: [] });
  expect(JSON.stringify(saved[0])).not.toContain("Plain and short.");
});

test("a layout picked for the draft is saved with it, and changing it hides the old file", async ({ page }) => {
  const { saved } = await studio(page, scripted());
  const layout = page.getByRole("combobox", { name: "Layout" });
  const save = page.getByRole("button", { name: "Save as a new version" });
  const pdf = page.getByRole("link", { name: "PDF" });
  await save.click();
  await expect(page.getByText("in the standard layout.")).toBeVisible();
  expect(saved[0].layout).toBeNull();
  await layout.selectOption("ats");
  await expect(pdf).toHaveCount(0);
  await expect(page.getByText(/Save again to get this one/)).toBeVisible();
  await save.click();
  await expect(page.getByText("in the ATS-friendly layout.")).toBeVisible();
  await expect(pdf).toBeVisible();
  expect(saved[1].layout).toBe("ats");
  const latex = page.getByRole("link", { name: "Download LaTeX" });
  await expect(latex).toHaveAttribute("href", /\/api\/resumes\/.+\/latex$/);
  await expect(latex).toHaveAccessibleDescription(/not compiled here/);
});
