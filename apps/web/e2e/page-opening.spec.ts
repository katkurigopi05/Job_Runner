import { expect, test, type Page } from "@playwright/test";

/** Hold the server's answer for one page until the test lets it go. */
async function hold(page: Page, path: string): Promise<() => void> {
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route((url) => url.pathname === path && url.searchParams.has("_rsc"), async (route) => {
    if (!route.request().headers()["next-router-prefetch"]) await held;
    await route.continue().catch(() => undefined);
  });
  return release;
}

const menu = (page: Page, name: string) =>
  page.getByRole("navigation", { name: "Main" }).getByRole("link", { name });

test("a menu click shows the next page's heading before the server answers", async ({ page }) => {
  const release = await hold(page, "/ranking");
  await page.goto("/profile");
  await menu(page, "Ranking").click();

  const main = page.getByRole("main");
  await expect(main.getByRole("heading", { level: 1, name: "Ranking" })).toBeVisible();
  await expect(main.getByText("Reading this page…")).toBeVisible();
  await expect(main.getByRole("heading", { level: 1, name: "Profile" })).toBeHidden();

  release();
  await expect(main.getByText(/Nudge the order of your feed/)).toBeVisible();
  await expect(main.getByText("Reading this page…")).toHaveCount(0);
  await expect(main.getByRole("heading", { level: 1 })).toHaveCount(1);
});

test("a second click replaces the first page's heading", async ({ page }) => {
  const releaseRanking = await hold(page, "/ranking");
  const releaseFinish = await hold(page, "/finish");
  await page.goto("/profile");
  const main = page.getByRole("main");
  await menu(page, "Ranking").click();
  await expect(main.getByRole("heading", { level: 1, name: "Ranking" })).toBeVisible();
  await menu(page, "Finish").click();
  await expect(main.getByRole("heading", { level: 1, name: "Finish" })).toBeVisible();
  await expect(main.getByRole("heading", { level: 1, name: "Ranking" })).toHaveCount(0);
  releaseRanking();
  releaseFinish();
  await expect(page).toHaveURL(/\/finish$/);
  await expect(main.getByText("Reading this page…")).toHaveCount(0);
});
