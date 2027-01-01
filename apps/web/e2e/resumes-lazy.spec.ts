import { expect, test } from "./silent";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;
const candidateId = "00000000-0000-4000-8000-000000000001";
const linkTargetId = "00000000-0000-4000-8000-000000000003";
const newestId = "00000000-0000-4000-8000-000000000004";
const olderId = "00000000-0000-4000-8000-000000000005";

const makeParsed = (id: string, version: number, skill: string) => ({
  id,
  version,
  contact: { name: "Alex Rivera", email: "alex@example.com" },
  sections: { skills: 1 },
  line_count: 3,
  parsed: {
    contact: { name: "Alex Rivera", email: "alex@example.com" },
    sections: { skills: [skill] },
    raw_lines: ["Alex Rivera", "Skills", skill],
  },
  layout: null,
});

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("an older résumé is not read until its button is pressed", async ({ page, request }) => {
  const now = "2026-01-15T12:00:00Z";
  await request.post(`${apiOrigin}/__resumes`, {
    data: {
      resumes: [
        { id: newestId, candidate_id: candidateId, version: 3, storage_ref: "v3", is_default: false, created_at: now },
        { id: linkTargetId, candidate_id: candidateId, version: 2, storage_ref: "v2", is_default: true, created_at: now },
        { id: olderId, candidate_id: candidateId, version: 1, storage_ref: "v1", is_default: false, created_at: now },
      ],
      parsed: {
        [newestId]: makeParsed(newestId, 3, "TypeScript"),
        [linkTargetId]: makeParsed(linkTargetId, 2, "Python"),
        [olderId]: makeParsed(olderId, 1, "Rust"),
      },
    },
  });

  await page.goto("/resumes");

  await expect(page.getByText("TypeScript")).toBeVisible();
  await expect(page.getByText("Python")).toBeVisible();
  await expect(page.getByText("Rust")).toHaveCount(0);

  const initialCalls = (await (await request.get(`${apiOrigin}/__calls`)).json()) as Array<{ path: string }>;
  const parsedPaths = initialCalls.map((c) => c.path).filter((p) => p.endsWith("/parsed"));
  expect(parsedPaths).toContain(`/resumes/${newestId}/parsed`);
  expect(parsedPaths).toContain(`/resumes/${linkTargetId}/parsed`);
  expect(parsedPaths).not.toContain(`/resumes/${olderId}/parsed`);

  const olderSection = page.locator("section", { has: page.getByRole("heading", { name: "V1", exact: true }) });
  const showButton = olderSection.getByRole("button", { name: "Show this résumé" });
  await expect(showButton).toHaveAttribute("aria-expanded", "false");

  await showButton.focus();
  await page.keyboard.press("Enter");

  await expect(olderSection.getByText("Rust")).toBeVisible();
  await expect(olderSection.getByRole("button", { name: "Hide this résumé" })).toHaveAttribute("aria-expanded", "true");

  const afterCalls = (await (await request.get(`${apiOrigin}/__calls`)).json()) as Array<{ path: string }>;
  expect(afterCalls.map((c) => c.path)).toContain(`/resumes/${olderId}/parsed`);
});

test("saving an edit keeps the city on the résumé", async ({ page, request }) => {
  const saved = makeParsed(linkTargetId, 2, "Python");
  const contact = { ...saved.contact, location: "Dublin, CA" };
  await request.post(`${apiOrigin}/__resumes`, {
    data: {
      resumes: [
        { id: linkTargetId, candidate_id: candidateId, version: 2, storage_ref: "v2", is_default: true, created_at: "2026-01-15T12:00:00Z" },
      ],
      parsed: { [linkTargetId]: { ...saved, contact, parsed: { ...saved.parsed, contact } } },
    },
  });
  await page.goto("/resumes");

  await page.getByRole("button", { name: /edit/i }).first().click();
  await expect(page.getByPlaceholder("city, state")).toHaveValue("Dublin, CA");
  await page.getByPlaceholder("phone").fill("(555) 010-4477");
  await page.getByRole("button", { name: /^Save/ }).first().click();

  const edit = `/resumes/${linkTargetId}/edit`;
  const sent = async () =>
    ((await (await request.get(`${apiOrigin}/__calls`)).json()) as Array<{ path: string; body?: { contact?: unknown } }>)
      .find((call) => call.path === edit)?.body?.contact;
  await expect.poll(sent).toMatchObject({ location: "Dublin, CA", phone: "(555) 010-4477" });
});
