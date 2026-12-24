import { expect, type Page, test } from "@playwright/test";

const model = "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS";
const sample = {
  model,
  shared_context: true,
  sampled_at: "2026-12-14T23:00:00Z",
  queue: null,
  gpus: [],
};

async function mockReadyKaggle(page: Page) {
  await page.route("**/api/chat/kaggle/models", (route) => route.fulfill({
    json: { chosen: model, default: model, models: [{ id: model, label: "Qwen4", context_tokens: 131072, verdicts: { writing: "passed", answers: "passed", typed: "passed" } }] },
  }));
  await page.route("**/api/chat/kaggle/setup", (route) => route.fulfill({ json: { running: false } }));
  await page.route("**/api/chat/kaggle/status", (route) => route.fulfill({
    json: { state: "ready", detail: "Model ready.", model, agent_slots: 4, context_tokens: 131072 },
  }));
}

async function openKaggle(page: Page) {
  await page.goto("/chat");
  await page.getByLabel("Model", { exact: true }).selectOption("kaggle");
  return page.getByRole("region", { name: "Kaggle live metrics" });
}

test("Kaggle panel updates queue, context and GPU metrics", async ({ page }) => {
  await mockReadyKaggle(page);
  let running = 2;
  await page.route("**/api/chat/kaggle/metrics", (route) => {
    return route.fulfill({
      json: {
        model,
        shared_context: true,
        sampled_at: "2026-12-14T23:00:00Z",
        queue: {
          active_requests: running,
          active_chat: 1,
          active_resume: running - 1,
          active_agent: 0,
          queued_requests: 1,
          oldest_queue_ms: 1200,
          reserved_context_tokens: 32000,
        },
        gpus: [{ index: 0, utilization_pct: 70, used_mib: 12288, total_mib: 15360, temperature_c: 48 }],
      },
    });
  });

  await page.goto("/chat");
  const provider = page.getByLabel("Model", { exact: true });
  await provider.selectOption("kaggle");
  const panel = page.getByRole("region", { name: "Kaggle live metrics" });
  await expect(panel.getByText("2 / 4 slots")).toBeVisible();
  await expect(panel.getByText("Oldest waiting 1.2 s")).toBeVisible();
  await expect(panel.getByLabel("Shared context reserved")).toHaveAttribute("value", "32000");
  await expect(panel.getByText("VRAM 12 GiB / 15 GiB")).toBeVisible();
  await expect(panel.getByText("GPU 0 · 48 °C")).toBeVisible();
  running = 1;
  await expect(panel.getByText("1 / 4 slots")).toBeVisible();
  await provider.selectOption("ollama");
  await expect(panel).toHaveCount(0);
});

test("Kaggle panel waits for setup before polling live metrics", async ({ page }) => {
  await page.route("**/api/chat/kaggle/models", (route) => route.fulfill({
    json: { chosen: "", default: "", models: [] },
  }));
  await page.route("**/api/chat/kaggle/setup", (route) => route.fulfill({
    json: { running: true, detail: "Loading weights…" },
  }));
  let samples = 0;
  await page.route("**/api/chat/kaggle/metrics", (route) => {
    samples++;
    return route.fulfill({ json: null });
  });
  await page.goto("/chat");
  await page.getByLabel("Model", { exact: true }).selectOption("kaggle");
  await expect(page.getByText("Loading weights…", { exact: false })).toBeVisible();
  await expect(page.getByRole("region", { name: "Kaggle live metrics" })).toHaveCount(0);
  expect(samples).toBe(0);
});

test("missed samples preserve the last readings and show their age", async ({ page }) => {
  await page.clock.install();
  await mockReadyKaggle(page);
  let samples = 0;
  await page.route("**/api/chat/kaggle/metrics", (route) => {
    samples++;
    return samples >= 2 && samples <= 4
      ? route.fulfill({ status: 503 })
      : route.fulfill({ json: { ...sample, gpus: [{ index: 0, utilization_pct: 20 }] } });
  });
  const panel = await openKaggle(page);
  const unavailable = panel.getByText("Live sample unavailable");
  await expect(panel.getByText("Utilization 20%")).toBeVisible();
  for (const count of [2, 3, 4]) {
    await page.clock.runFor(5100);
    await expect.poll(() => samples).toBe(count);
    if (count < 4) await expect(unavailable).toHaveCount(0);
  }
  await expect(unavailable).toBeVisible();
  // Three missed polls is 15 s at least. The installed clock also runs in real
  // time, so a slow machine reads later than that.
  await expect(panel.getByText(/Last updated (1[5-9]|[2-9]\d) s ago/)).toBeVisible();
  await expect(panel.getByText("Utilization 20%")).toBeVisible();

  await page.clock.runFor(5100);
  await expect.poll(() => samples).toBe(5);
  await expect(unavailable).toHaveCount(0);
});

test("returning to a visible tab samples without waiting for the next poll", async ({ page }) => {
  await page.clock.install();
  await mockReadyKaggle(page);
  let samples = 0;
  await page.route("**/api/chat/kaggle/metrics", (route) => route.fulfill({
    json: { ...sample, gpus: [{ index: 0, utilization_pct: ++samples }] },
  }));
  const panel = await openKaggle(page);
  await expect(panel.getByText("Utilization 1%", { exact: true })).toBeVisible();

  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await page.clock.runFor(5100);
  expect(samples).toBe(1);
  await page.evaluate(() => {
    Reflect.deleteProperty(document, "visibilityState");
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await expect(panel.getByText("Utilization 2%", { exact: true })).toBeVisible();
});

test("a hung metrics fetch is aborted and sampling resumes", async ({ page }) => {
  await page.clock.install();
  await mockReadyKaggle(page);
  let samples = 0;
  let aborted = 0;
  page.on("requestfailed", (request) => {
    if (request.url().endsWith("/api/chat/kaggle/metrics")) aborted++;
  });
  await page.route("**/api/chat/kaggle/metrics", async (route) => {
    if (++samples > 1) await route.fulfill({ json: sample });
  });
  const panel = await openKaggle(page);
  await expect.poll(() => samples).toBe(1);
  await page.clock.runFor(7100);
  await expect.poll(() => aborted).toBe(1);

  await page.clock.runFor(5100);
  await expect(panel.getByText(/Last updated/)).toBeVisible();
  expect(samples).toBe(2);
});

test("unknown queue readings are marked as not reported", async ({ page }) => {
  await mockReadyKaggle(page);
  await page.route("**/api/chat/kaggle/metrics", (route) => route.fulfill({ json: sample }));
  const panel = await openKaggle(page);
  await expect(panel.getByText(/Last updated/)).toBeVisible();
  const context = panel.getByText("Context reserved", { exact: true }).locator("..");
  await expect(context.getByText("not reported", { exact: true })).toBeVisible();
});

test("Kaggle panel shows host readings and the latest call timings", async ({ page }) => {
  await mockReadyKaggle(page);
  await page.route("**/api/chat/kaggle/metrics", (route) => route.fulfill({
    json: {
      ...sample,
      host: { cpu_pct: 0, ram_used_mib: 2048, ram_total_mib: 16384, uptime_s: 3660 },
    },
  }));

  const panel = await openKaggle(page);
  const host = panel.getByRole("group", { name: "Kaggle host" });
  await expect(host.getByText("0%", { exact: true })).toBeVisible();
  await expect(host.getByText("2 GiB / 16 GiB")).toBeVisible();
  await expect(host.getByText("1 h 1 min")).toBeVisible();

  const timings = panel.getByRole("table", { name: "Last 20 calls" });
  const known = timings.getByRole("row").filter({ hasText: "fixture-kaggle" });
  await expect(known.getByRole("cell")).toHaveText([
    "kaggle", "fixture-kaggle", "42", "18", "250 ms", "12.5",
  ]);
  const unknown = timings.getByRole("row").filter({ hasText: "ollama" });
  await expect(unknown.getByRole("cell")).toHaveText(["ollama", "—", "0", "—", "—", "—"]);
});

test("Kaggle panel hides the host for older snapshots and marks missing readings", async ({ page }) => {
  await mockReadyKaggle(page);
  await page.route("**/api/chat/kaggle/metrics", (route) => route.fulfill({ json: sample }));
  const panel = await openKaggle(page);
  await expect(panel.getByText(/Last updated/)).toBeVisible();
  const host = panel.getByRole("group", { name: "Kaggle host" });
  await expect(host).toHaveCount(0);

  await page.route("**/api/chat/kaggle/metrics", (route) => route.fulfill({
    json: {
      ...sample,
      host: { cpu_pct: null, ram_used_mib: null, ram_total_mib: 16384, uptime_s: null },
    },
  }));
  await expect(host.getByText("—", { exact: true })).toHaveCount(2);
  await expect(host.getByText("— / 16 GiB")).toBeVisible();
});


test("Kaggle shows the verdict for the selected model", async ({ page }) => {
  await mockReadyKaggle(page);
  const other = "unsloth/Qwen3.8-27B-GGUF:UD-Q6_K";
  let otherVerdict = "untested";
  await page.route("**/api/chat/kaggle/models", (route) => route.fulfill({
    json: {
      chosen: model,
      default: model,
      models: [
        { id: model, label: "Qwen4", context_tokens: 131072, verdicts: { writing: "passed", answers: "passed", typed: "passed" } },
        { id: other, label: "Qwen3.8", context_tokens: 16384, verdicts: { writing: otherVerdict, answers: otherVerdict === "failed" ? "passed" : "untested", typed: otherVerdict === "failed" ? "passed" : "untested" } },
      ],
    },
  }));
  await page.route("**/api/chat/kaggle/metrics", (route) => route.fulfill({ json: sample }));
  await openKaggle(page);
  await expect(page.getByText("Passed: writing, answers, typed")).toBeVisible();
  await page.getByLabel("Kaggle model").selectOption(other);
  await expect(page.getByText("Not tested yet")).toBeVisible();

  otherVerdict = "failed";
  await openKaggle(page);
  await page.getByLabel("Kaggle model").selectOption(other);
  await expect(page.getByText("Not used for: writing")).toBeVisible();
});
