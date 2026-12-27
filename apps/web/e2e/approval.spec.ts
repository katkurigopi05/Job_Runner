import { test as base, expect, type Locator, type Page } from "@playwright/test";

type Mode = "mouse" | "keyboard" | "phone";

const test = base.extend<{ mode: Mode; runtimeErrors: string[] }>({
  mode: ["mouse", { option: true }],
  runtimeErrors: [async ({ page }, use) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error") errors.push(message.text());
    });
    await use(errors);
    expect(errors, "browser runtime/console errors").toEqual([]);
  }, { auto: true }],
});

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const PHONE = { width: 390, height: 844 };
const MOST_TAB_STOPS = 80;

const CHANGED = "This application changed since you opened it. Look it over again, then approve it.";
const QUEUED = "1 approved application is queued to be sent.";
const START_DATE = { key: "start_date", label: "Earliest start date", kind: "text" };
const FIRST = {
  filled: [{ ...START_DATE, value: "4 January 2027" }],
  unanswered: [
    { key: "why", question: "Why Example Cloud?", kind: "textarea", options: [] },
    {
      key: "team", question: "Which team interests you most?", kind: "single_select",
      options: [{ label: "Data platform", value: "71" }, { label: "Storage", value: "72" }],
    },
  ],
};
const SECOND = { ...FIRST, filled: [{ ...START_DATE, value: "1 February 2027" }] };
const UNCERTAIN = {
  filled: FIRST.filled,
  submission_uncertain: true,
  attempted_at: "2026-01-15T12:00:00+00:00",
  reason:
    "A previous submission was attempted at 2026-01-15T12:00:00+00:00. The employer may already " +
    "have received it. Check the employer's site and your email, then choose " +
    "“It was sent” or “It was not sent”.",
};

const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });
const nothingWaits = (page: Page) => page.getByText("Nothing is waiting on you.");

async function show(page: Page, review: object) {
  expect((await page.request.post(`${apiOrigin}/__approval`, { data: { review } })).ok()).toBeTruthy();
}

async function status(page: Page): Promise<string> {
  const [application] = await (await page.request.get(`${apiOrigin}/applications`)).json();
  return application.status;
}

/** What the page posted about the application, oldest first. */
async function posted(page: Page) {
  const calls: { method: string; path: string; body: Record<string, unknown> }[] =
    await (await page.request.get(`${apiOrigin}/__calls`)).json();
  return calls
    .filter(({ method, path }) => method === "POST" && path.startsWith("/applications/"))
    .map(({ path, body }) => ({ route: path.split("/").at(-1), body }));
}

/** Reach it as a keyboard user does: by Tab alone, wherever the focus is now. */
async function tabTo(page: Page, target: Locator) {
  for (let stop = 0; stop < MOST_TAB_STOPS; stop += 1) {
    await page.keyboard.press("Tab");
    if (await target.evaluate((element) => element === document.activeElement)) {
      await expect(target).toBeInViewport();
      return;
    }
  }
  throw new Error("Tab never reached it");
}

async function press(page: Page, mode: Mode, name: string) {
  const target = button(page, name);
  await expect(target).toBeEnabled();
  if (mode === "keyboard") {
    await tabTo(page, target);
    await page.keyboard.press("Enter");
  } else if (mode === "phone") {
    await target.tap();
  } else {
    await target.click();
  }
}

async function answer(page: Page, mode: Mode) {
  const why = page.getByLabel("Why Example Cloud?");
  const team = page.getByLabel("Which team interests you most?");
  const note = page.getByPlaceholder("note to self (optional)");
  if (mode === "keyboard") {
    await tabTo(page, why);
    await page.keyboard.type("Invented answer.");
    await tabTo(page, team);
    await page.keyboard.type("Data");
    await tabTo(page, note);
    await page.keyboard.type("Invented note.");
  } else {
    await why.fill("Invented answer.");
    await team.selectOption({ label: "Data platform" });
    await note.fill("Invented note.");
  }
  await expectAnswered(page);
}

async function expectAnswered(page: Page) {
  await expect(page.getByLabel("Why Example Cloud?")).toHaveValue("Invented answer.");
  await expect(page.getByLabel("Which team interests you most?")).toHaveValue("71");
  await expect(page.getByPlaceholder("note to self (optional)")).toHaveValue("Invented note.");
}

async function expectFits(page: Page) {
  const width = page.viewportSize()?.width ?? 0;
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
}

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

for (const mode of ["mouse", "keyboard", "phone"] as const) {
  test.describe(`with a ${mode}`, () => {
    test.use({ mode, ...(mode === "phone" ? { viewport: PHONE, hasTouch: true } : {}) });

    test("an old page is refused, shows the new version, and that can be approved", async ({ page }) => {
      await show(page, FIRST);
      await page.goto("/review");
      await answer(page, mode);

      await show(page, SECOND);
      await press(page, mode, "Approve & submit");
      await expect(page.getByText(CHANGED)).toBeInViewport();
      expect(await status(page)).toBe("needs_review");
      await expectFits(page);

      // Looking again: the new version is here, and nothing typed was lost.
      const filled = page.getByText("1 Field Filled from your profile");
      await filled.click();
      await expect(page.getByText("Earliest start date")).toBeVisible();
      await expect(page.getByText("1 February 2027")).toBeVisible();
      await expect(page.getByText("4 January 2027")).toHaveCount(0);
      await expectAnswered(page);

      await press(page, mode, "Approve & submit");
      await expect(nothingWaits(page)).toBeVisible();
      await expect(page.getByRole("status").getByText(QUEUED)).toBeVisible();
      expect(await status(page)).toBe("running");

      const [refused, approved, ...others] = await posted(page);
      expect(others).toEqual([]);
      expect(refused.body.review_fingerprint).not.toBe(approved.body.review_fingerprint);
      expect(approved.body.answers).toEqual({ why: "Invented answer.", team: "71" });
    });

    test("a send that may have arrived is settled as sent", async ({ page }) => {
      await show(page, UNCERTAIN);
      await page.goto("/review");
      await expect(page.getByText("The employer may already have received it.")).toBeVisible();
      await expect(page.getByText("a slow request still reaches them")).toBeVisible();
      await expect(button(page, "Reject")).toHaveCount(0);
      await expect(button(page, "Approve & submit")).toHaveCount(0);
      await expectFits(page);

      await press(page, mode, "It was sent");
      await expect(nothingWaits(page)).toBeVisible();
      expect(await status(page)).toBe("submitted");
      await expect(page.getByText(QUEUED)).toHaveCount(0);
      expect((await posted(page)).map(({ route }) => route)).toEqual(["submitted"]);
    });

    test("a send that did not arrive can be approved again", async ({ page }) => {
      await show(page, UNCERTAIN);
      await page.goto("/review");

      await press(page, mode, "It was not sent");
      await expect(button(page, "Reject")).toBeVisible();
      await expect(page.getByText("The employer may already have received it.")).toHaveCount(0);
      expect(await status(page)).toBe("needs_review");

      await press(page, mode, "Approve & submit");
      await expect(nothingWaits(page)).toBeVisible();
      await expect(page.getByRole("status").getByText(QUEUED)).toBeVisible();
      expect(await status(page)).toBe("running");
      expect((await posted(page)).map(({ route }) => route)).toEqual(["not-submitted", "review"]);
    });

    test("an old page cannot reject a send that may have arrived", async ({ page }) => {
      await show(page, FIRST);
      await page.goto("/review");
      await show(page, UNCERTAIN);

      await press(page, mode, "Reject");
      await expect(page.getByText("cannot reject: the last attempt to send this may have")).toBeInViewport();
      await expect(button(page, "Reject")).toHaveCount(0);
      expect(await status(page)).toBe("needs_review");

      // Settled, the refusal is no longer true, so it goes.
      await press(page, mode, "It was not sent");
      await expect(button(page, "Reject")).toBeVisible();
      await expect(page.getByText("cannot reject")).toHaveCount(0);
    });

    test("a job whose text changed says so, and can be rejected", async ({ page }) => {
      await show(page, {
        filled: FIRST.filled,
        reason: "changed since approval: the job's text; review it again",
      });
      await page.goto("/review");
      await expect(page.getByText("changed since approval: the job's text; review it again")).toBeVisible();
      await expectFits(page);

      await press(page, mode, "Reject");
      await expect(nothingWaits(page)).toBeVisible();
      expect(await status(page)).toBe("failed");
    });
  });
}

test("an answer does not move to a question that was reworded", async ({ page }) => {
  await show(page, FIRST);
  await page.goto("/review");
  await answer(page, "mouse");

  const [why, team] = FIRST.unanswered;
  await show(page, { ...FIRST, unanswered: [{ ...why, question: "Why not Example Cloud?" }, team] });
  await press(page, "mouse", "Approve & submit");
  await expect(page.getByText(CHANGED)).toBeVisible();
  await expect(page.getByLabel("Why not Example Cloud?")).toHaveValue("");
  await expect(page.getByLabel("Which team interests you most?")).toHaveValue("71");
});
