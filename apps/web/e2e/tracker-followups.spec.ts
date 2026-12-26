import { test as base, expect, type APIRequestContext, type Page } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;
const BAD_REQUEST = /the server responded with a status of 400/;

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

async function setFollowupsMode(
  request: APIRequestContext,
  mode: Record<string, unknown>,
) {
  expect(
    (await request.post(`${apiOrigin}/__followups-mode`, { data: mode })).ok(),
  ).toBeTruthy();
}

async function followupPosts(request: APIRequestContext) {
  const calls = (await (await request.get(`${apiOrigin}/__calls`)).json()) as {
    method: string;
    path: string;
    body: { provider?: string; share_mail?: boolean } | null;
  }[];
  return calls.filter(
    (call) => call.method === "POST" && call.path.endsWith("/followups"),
  );
}

async function openFirstRecruiterPanel(page: Page) {
  await page.goto("/tracker");
  const row = page
    .getByRole("table")
    .locator("tbody")
    .getByRole("row")
    .filter({ hasText: "Software Engineer, Agent Tools" });
  await row.getByRole("button", { name: "Recruiter", exact: true }).click();
  const panel = page.getByRole("region", {
    name: "Recruiter panel for Software Engineer, Agent Tools",
  });
  await expect(panel).toBeVisible();
  return { row, panel };
}

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
  expect((await request.post(`${apiOrigin}/__table-fixtures`)).ok()).toBeTruthy();
});

test("defaults to Local on every open, hides share tick until Kaggle is chosen, and has no Send button", async ({
  page,
  request,
}) => {
  const { row, panel } = await openFirstRecruiterPanel(page);

  await expect(panel).toContainText("maya.recruiter@example.com");
  await expect(panel).toContainText("Interview schedule for Agent Tools");
  await expect(panel).toContainText("8 days since last contact");
  await expect(panel).toContainText("Earlier drafts");
  await expect(panel).toContainText("Jan 12, 2026");

  // Local is preselected and the Kaggle share checkbox is not rendered.
  const localRadio = panel.getByRole("radio", { name: "Local", exact: true });
  const kaggleRadio = panel.getByRole("radio", { name: "Kaggle", exact: true });
  const shareCheckbox = panel.getByRole("checkbox", {
    name: "Share the recruiter's last message",
  });
  await expect(localRadio).toBeChecked();
  await expect(kaggleRadio).not.toBeChecked();
  await expect(shareCheckbox).toHaveCount(0);
  await expect(panel.getByRole("button", { name: /send/i })).toHaveCount(0);

  // Choosing Kaggle reveals the unchecked share tick and its Kaggle notice.
  await kaggleRadio.check();
  await expect(shareCheckbox).toBeVisible();
  await expect(shareCheckbox).not.toBeChecked();
  await expect(panel).toContainText("Kaggle notebook");

  // Tick share, close the panel, reopen: Local must be preselected again.
  await shareCheckbox.check();
  await expect(shareCheckbox).toBeChecked();
  await panel.getByRole("button", { name: "Close", exact: true }).click();
  await expect(panel).toHaveCount(0);

  await row.getByRole("button", { name: "Recruiter", exact: true }).click();
  await expect(panel).toBeVisible();
  await expect(localRadio).toBeChecked();
  await expect(shareCheckbox).toHaveCount(0);

  // Drafting with Local sends provider=local and share_mail=false.
  await panel.getByRole("button", { name: "Draft follow-up", exact: true }).click();
  const draftBox = panel.getByRole("textbox", { name: /Draft text/ });
  await expect(draftBox).toBeEditable();
  await expect(draftBox).toHaveValue(
    "Hi Maya, following up on my Software Engineer, Agent Tools application.",
  );

  // Drafting with Kaggle + share tick sends provider=kaggle and share_mail=true.
  await kaggleRadio.check();
  await shareCheckbox.check();
  await panel.getByRole("button", { name: "Draft follow-up", exact: true }).click();
  await expect(draftBox).toHaveValue(
    "Hi Maya, following up on your last note regarding Agent Tools.",
  );
  await expect(panel).toContainText("Kaggle");

  const posts = await followupPosts(request);
  expect(posts.map((p) => p.body)).toEqual([
    { provider: "local", share_mail: false },
    { provider: "kaggle", share_mail: true },
  ]);
});

test("shows the server error message when a follow-up draft is refused", async ({
  page,
  request,
  runtimeErrors,
}) => {
  await setFollowupsMode(request, {
    refuseMessage:
      "Refused: follow-up drafts cannot discuss salary or work authorization.",
  });

  const { panel } = await openFirstRecruiterPanel(page);
  await panel.getByRole("button", { name: "Draft follow-up", exact: true }).click();

  await expect(
    panel
      .getByRole("alert")
      .filter({
        hasText:
          "Refused: follow-up drafts cannot discuss salary or work authorization.",
      }),
  ).toBeVisible();

  expect(runtimeErrors.length).toBeGreaterThanOrEqual(1);
  for (const err of runtimeErrors) {
    expect(err).toMatch(BAD_REQUEST);
  }
  runtimeErrors.length = 0;
});

test("edits the follow-up draft and copies the edited text", async ({
  context,
  page,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const { panel } = await openFirstRecruiterPanel(page);

  await panel.getByRole("button", { name: "Draft follow-up", exact: true }).click();
  const expected =
    "Hi Maya, following up on my Software Engineer, Agent Tools application.";
  const draftBox = panel.getByRole("textbox", { name: /Draft text/ });
  await expect(draftBox).toBeEditable();
  await expect(draftBox).toHaveValue(expected);
  // Owner, 2026-12-21: every draft carries this warning.
  await expect(draftBox).toHaveAccessibleDescription(
    /Check before sending: never state your work authorization, work history or pay/,
  );

  const edited = `${expected} Is Tuesday still good?`;
  await draftBox.fill(edited);
  await expect(panel.getByRole("button", { name: /send/i })).toHaveCount(0);
  await panel.getByRole("button", { name: "Copy", exact: true }).click();
  await expect(panel.getByRole("status").filter({ hasText: "Copied" })).toBeVisible();

  const clipboardText = await page.evaluate(() => navigator.clipboard.readText());
  expect(clipboardText).toBe(edited);
});
