import { expect, test } from "@playwright/test";

test("Kaggle panel updates queue, context and GPU metrics", async ({ page }) => {
  const model = "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS";
  await page.route("**/api/chat/kaggle/models", (route) => route.fulfill({
    json: { chosen: model, default: model, models: [{ id: model, label: "Qwen4", context_tokens: 131072 }] },
  }));
  await page.route("**/api/chat/kaggle/setup", (route) => route.fulfill({ json: { running: false } }));
  await page.route("**/api/chat/kaggle/status", (route) => route.fulfill({
    json: { state: "ready", detail: "Model ready.", model, agent_slots: 4, context_tokens: 131072 },
  }));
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
