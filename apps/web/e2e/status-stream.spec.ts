import { expect, test } from "@playwright/test";

test("a status event updates the Desk and its shell at mobile width", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => {
    class FixtureEventSource extends EventTarget {
      static connections: FixtureEventSource[] = [];
      onopen: (() => void) | null = null;

      constructor(readonly url: string) {
        super();
        FixtureEventSource.connections.push(this);
      }

      close() {}
    }
    Object.defineProperty(window, "EventSource", { value: FixtureEventSource });
    window.addEventListener("fixture-status", () => {
      for (const connection of FixtureEventSource.connections) {
        connection.onopen?.();
        connection.dispatchEvent(new MessageEvent("status", {
          data: JSON.stringify({ counts: {
            queued: 0, running: 0, needs_review: 7, needs_otp: 0, submitted: 0, failed: 0,
          } }),
        }));
      }
    });
  });

  await page.goto("/");
  // The Desk arrives after its frame and listens for itself. The real stream
  // tells each new listener the counts; this one says them once.
  await expect(page.getByRole("heading", { name: /waiting on you/ })).toBeVisible();
  await expect.poll(() => page.evaluate(() => (
    EventSource as unknown as { connections: Array<{ url: string }> }
  ).connections.length)).toBeGreaterThan(1);

  await page.evaluate(() => window.dispatchEvent(new Event("fixture-status")));
  await expect(page.getByRole("heading", { name: "7 waiting on you" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.keyboard.press("Tab");
  expect(await page.evaluate(() => document.activeElement?.tagName)).toMatch(/^(A|BUTTON)$/);
});
