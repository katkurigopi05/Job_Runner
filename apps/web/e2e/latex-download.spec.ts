import { expect, test } from "./silent";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;
const resume = {
  id: "00000000-0000-4000-8000-000000000004",
  candidate_id: "00000000-0000-4000-8000-000000000001",
  version: 7,
  storage_ref: "v7",
  is_default: true,
  created_at: "2026-01-15T12:00:00Z",
};
const parsed = {
  id: resume.id,
  version: 7,
  contact: { name: "Alex Rivera", email: "alex@example.com" },
  sections: { skills: 1 },
  line_count: 3,
  parsed: {
    contact: { name: "Alex Rivera", email: "alex@example.com" },
    sections: { skills: ["Python"] },
    raw_lines: ["Alex Rivera", "Skills", "Python"],
  },
  layout: null,
};
const BUILT = "**/api/resumes/*/latex-pdf?look=*";

test.beforeEach(async ({ page, request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
  await request.post(`${apiOrigin}/__resumes`, {
    data: { resumes: [resume], parsed: { [resume.id]: parsed } },
  });
  await page.goto("/resumes");
});

test("a résumé downloads as a LaTeX PDF in the look picked, with what it took to fit", async ({ page }) => {
  const asked: string[] = [];
  await page.route(BUILT, (route) => {
    asked.push(new URL(route.request().url()).searchParams.get("look") ?? "");
    return route.fulfill({
      status: 200,
      contentType: "application/pdf",
      headers: {
        "content-disposition": 'attachment; filename="Alex_Rivera_latex_plain.pdf"',
        "x-latex-note": "Set at 8pt type so it fits.",
      },
      body: "%PDF-1.7",
    });
  });
  const downloading = page.waitForEvent("download");

  await page.getByRole("combobox", { name: "LaTeX look for résumé v7" }).selectOption("plain");
  await page.getByRole("button", { name: "Download résumé v7 as a LaTeX PDF" }).click();

  expect((await downloading).suggestedFilename()).toBe("Alex_Rivera_latex_plain.pdf");
  expect(asked).toEqual(["plain"]);
  await expect(page.getByText("Set at 8pt type so it fits.")).toBeVisible();
});

test("a build that is refused says why on the page", async ({ page }) => {
  await page.route(BUILT, (route) =>
    route.fulfill({
      status: 400,
      json: { error: { code: "invalid_request", message: "LaTeX is not installed here." } },
    }),
  );
  const download = page.getByRole("button", { name: "Download résumé v7 as a LaTeX PDF" });

  await download.click();

  await expect(page.getByText("LaTeX is not installed here.")).toBeVisible();
  await expect(download).toBeEnabled();
});
