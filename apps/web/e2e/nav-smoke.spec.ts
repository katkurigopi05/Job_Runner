import { expect, test } from "@playwright/test";

// Excalidraw registers a legacy unload handler. Enable it in this browser so
// the smoke test can treat every emitted console error as a failure.
test.use({ launchOptions: { args: ["--disable-features=DeprecateUnload"] } });

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? 18321}`;

test("every dashboard navigation destination loads without errors", async ({ page, request }) => {
  test.setTimeout(90_000);
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBe(true);

  const failures: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") failures.push(`Console: ${message.text()}`);
  });
  page.on("pageerror", (error) => failures.push(`Uncaught: ${error.message}`));
  page.on("requestfailed", (failed) => {
    failures.push(`${failed.method()} ${failed.url()}: ${failed.failure()?.errorText}`);
  });
  page.on("response", (response) => {
    if (response.status() >= 400) failures.push(`${response.status()} ${response.url()}`);
  });

  await page.goto("/", { waitUntil: "networkidle" });
  const links = await page.getByRole("navigation", { name: "Main" }).getByRole("link")
    .evaluateAll((anchors) => anchors.map((anchor) => anchor.getAttribute("href")!));
  expect(links).toContain("/");

  let checkedApiFailures = 0;
  for (const href of links) {
    await test.step(href, async () => {
      const destination = new URL(href, page.url()).href;
      if (page.url() !== destination) await page.goto(href, { waitUntil: "networkidle" });
      await expect.soft(page).toHaveURL(destination);
      await expect.soft(page.getByRole("main")).toBeVisible();

      const response = await request.get(`${apiOrigin}/__failures`);
      expect(response.ok()).toBe(true);
      const apiFailures: string[] = await response.json();
      const pageFailures = [...failures.splice(0), ...apiFailures.slice(checkedApiFailures)];
      checkedApiFailures = apiFailures.length;
      expect.soft(pageFailures, `Failed requests or browser errors on ${href}`).toEqual([]);
    });
  }
});
