import { expect, test } from "./silent";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("a PDF style is picked and survives a reload", async ({ page }) => {
  await page.goto("/resumes");
  const styles = page.getByRole("group", { name: "PDF style" });
  await expect(styles.getByRole("radio")).toHaveCount(5);
  await expect(styles.getByRole("radio", { name: /^Standard/ })).toBeChecked();

  for (const name of [/^Blue/, /^Plain/, /^CV template, blue/, /^CV template, plain/]) {
    await styles.getByRole("radio", { name }).click();
    await expect(styles.getByRole("radio", { name })).toBeChecked();
    await expect(styles.getByRole("radio", { name })).toBeEnabled();
  }
  await page.reload();
  await expect(styles.getByRole("radio", { name: /^CV template, plain/ })).toBeChecked();
});

test("without LaTeX only the standard style can be picked, and the page says what to run", async ({ page, request }) => {
  await request.post(`${apiOrigin}/__pdf-style`, {
    data: { style: "standard", fixed: false, latex_ready: false },
  });
  await page.goto("/resumes");
  const styles = page.getByRole("group", { name: "PDF style" });
  await expect(styles.getByRole("radio", { name: /^Blue/ })).toBeDisabled();
  await expect(styles.getByRole("radio", { name: /^Standard/ })).toBeEnabled();
  await expect(page.getByText("run make latex once")).toBeVisible();
});

test("a résumé that is not in the picked style says why", async ({ page, request }) => {
  const id = "00000000-0000-4000-8000-000000000004";
  const contact = { name: "Alex Rivera", email: "alex@example.com" };
  const detail = "This file is in the standard style, not blue. LaTeX took too long and was stopped.";
  await request.post(`${apiOrigin}/__resumes`, {
    data: {
      resumes: [{ id, candidate_id: "00000000-0000-4000-8000-000000000001", version: 7, storage_ref: "v7", is_default: true, created_at: "2026-01-15T12:00:00Z" }],
      parsed: {
        [id]: {
          id, version: 7, contact, sections: { skills: 1 }, line_count: 3,
          parsed: { contact, sections: { skills: ["Python"] }, raw_lines: ["Alex Rivera", "Python"] },
          layout: { pages: 1, lines: [3], findings: [{ code: "pdf_style", page: 1, detail }] },
        },
      },
    },
  });
  await page.goto("/resumes");
  await expect(page.getByText(detail)).toHaveCount(1);
});
