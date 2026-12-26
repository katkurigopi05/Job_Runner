import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;

test("an edited résumé is shown beside the original, line by line", async ({ page, request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
  await request.post(`${apiOrigin}/__resume-review`, { data: { ownerEdit: true } });
  await page.goto("/review");

  await expect(page.getByText("you edited this résumé after tailoring wrote it")).toBeVisible();
  const changes = page.getByRole("list", { name: "Changes from your original résumé" });
  await expect(changes.getByRole("listitem")).toHaveCount(1);
  await expect(changes.getByText("Built data pipelines in Python with 50 endpoints.")).toBeVisible();
  await expect(changes.getByText("Built Apache Spark data pipelines in Python.")).toBeVisible();
});
