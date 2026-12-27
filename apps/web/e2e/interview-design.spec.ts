import { readFile } from "node:fs/promises";
import { test as base, expect } from "@playwright/test";

function isAllowedLocalUrl(rawUrl: string): boolean {
  if (rawUrl.startsWith("data:") || rawUrl.startsWith("blob:") || rawUrl.startsWith("about:")) {
    return true;
  }
  try {
    const parsed = new URL(rawUrl);
    return parsed.hostname === "127.0.0.1";
  } catch {
    return false;
  }
}

const test = base.extend<{
  runtimeErrors: string[];
  externalRequests: string[];
}>({
  runtimeErrors: [async ({ page }, use) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() !== "error") return;
      const text = message.text();
      // Excalidraw 0.18.1 attaches a legacy window `unload` listener, which Chromium
      // logs as a Permissions-Policy deprecation violation.
      if (text.includes("Permissions policy violation: unload is not allowed")) return;
      errors.push(text);
    });
    await use(errors);
    expect(errors, "browser runtime/console errors").toEqual([]);
  }, { auto: true }],
  externalRequests: [async ({ page }, use) => {
    const external: string[] = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!isAllowedLocalUrl(url)) {
        external.push(`${request.method()} ${url}`);
      }
    });
    await use(external);
    expect(external, "requests leaving 127.0.0.1").toEqual([]);
  }, { auto: true }],
});

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBeTruthy();
});

test("renders local-only whiteboard with no external requests or excalidraw.com links", async ({ page }) => {
  const response = await page.goto("/interview/system-design");
  expect(response?.status()).toBe(200);

  await expect(page.locator("main h1")).toContainText("System Design Whiteboard");
  await expect(page.getByTestId("whiteboard-placeholder")).toBeVisible();
  await expect(page.getByTestId("excalidraw-host")).toHaveCount(0);

  const canvasSection = page.locator('section[aria-label="Diagram canvas"]');
  const beforeBox = await canvasSection.boundingBox();
  expect(beforeBox).not.toBeNull();

  await page.getByRole("button", { name: "Open whiteboard" }).click();
  await expect(page.getByTestId("excalidraw-host")).toBeVisible();
  await expect(page.locator(".excalidraw canvas").first()).toBeVisible();

  const afterBox = await canvasSection.boundingBox();
  expect(afterBox?.height).toBe(beforeBox?.height);
  expect(afterBox?.y).toBe(beforeBox?.y);

  const assetPath = await page.evaluate(() => (window as { EXCALIDRAW_ASSET_PATH?: string }).EXCALIDRAW_ASSET_PATH);
  expect(assetPath).toBe("/excalidraw-assets/");

  // Library browser, collaboration, and excalidraw.com links must stay off.
  await expect(page.locator('a[href*="excalidraw.com"]')).toHaveCount(0);
  await expect(page.locator(".excalidraw .default-sidebar-trigger")).toBeHidden();

  // Open the main menu and confirm no excalidraw.com links or collaboration controls appear.
  const menuButton = page.locator('[data-testid="main-menu-trigger"]');
  await expect(menuButton).toBeVisible();
  await menuButton.click();
  await expect(page.locator('a[href*="excalidraw.com"]')).toHaveCount(0);
  await expect(page.getByText("Live collaboration", { exact: false })).toHaveCount(0);
  await page.keyboard.press("Escape");

  // Confirm the Whiteboard link exists in the Interview nav.
  await expect(page.locator('nav a[href="/interview/system-design"]')).toBeVisible();
});

test("loads a prompt, draws a scene, autosaves, exports PNG locally, and reloads a saved session", async ({
  page,
  request,
}) => {
  await page.goto("/interview/system-design");
  await page.getByRole("button", { name: "Open whiteboard" }).click();
  await expect(page.locator(".excalidraw canvas").first()).toBeVisible();

  // Pick a prompt from the mocked prompt list.
  const promptSelect = page.getByLabel("System-design prompt");
  await expect(promptSelect.locator('option[value="url-shortener"]')).toHaveCount(1);
  await promptSelect.selectOption("url-shortener");
  await expect(page.getByTestId("selected-prompt-card")).toContainText("URL Shortener");
  await expect(page.getByTestId("selected-prompt-card")).toContainText("read scaling");

  // Draw a rectangle on the Excalidraw canvas.
  const canvas = page.locator(".excalidraw canvas.interactive");
  await expect(canvas).toBeVisible();
  const box = await canvas.boundingBox();
  expect(box).not.toBeNull();

  const rectTool = page.locator('label[title*="Rectangle"], button[aria-label*="Rectangle"]').first();
  if (await rectTool.isVisible()) {
    await rectTool.click();
  } else {
    await page.keyboard.press("2");
  }

  await page.mouse.move(box!.x + 160, box!.y + 140);
  await page.mouse.down();
  await page.mouse.move(box!.x + 320, box!.y + 240, { steps: 6 });
  await page.mouse.up();

  await expect(page.getByTestId("design-element-count")).toHaveText("1 shape");
  await expect(page.getByTestId("design-save-status")).toContainText("Unsaved changes");

  // Add architecture notes.
  const notesBox = page.getByLabel("Architecture notes");
  await notesBox.fill("Edge CDN -> API Gateway -> Redis cache -> Sharded Postgres");

  // Wait for the real 10-second autosave timer to persist the session via POST.
  await expect(page.getByTestId("design-save-status")).toContainText("Saved", { timeout: 15_000 });
  const savedIdBadge = page.getByTestId("design-session-id");
  await expect(savedIdBadge).toBeVisible();

  const callsAfterPost = (await (await request.get(`${apiOrigin}/__calls`)).json()) as Array<{
    method: string;
    path: string;
    body?: { prompt_id?: string | null; scene?: { elements?: unknown[] }; notes?: string };
  }>;
  const postCalls = callsAfterPost.filter((c) => c.method === "POST" && c.path === "/interview/design/sessions");
  expect(postCalls).toHaveLength(1);
  expect(postCalls[0].body?.prompt_id).toBe("url-shortener");
  expect(postCalls[0].body?.scene?.elements?.length).toBe(1);
  expect(postCalls[0].body?.notes).toContain("Redis cache");

  // Edit notes and trigger an immediate update via PATCH.
  await notesBox.fill("Edge CDN -> API Gateway -> Redis cache -> Sharded Postgres\nRead/write ratio 100:1");
  await page.getByRole("button", { name: "Save now", exact: true }).click();
  await expect(page.getByTestId("design-save-status")).toContainText("Saved");

  const callsAfterPatch = (await (await request.get(`${apiOrigin}/__calls`)).json()) as Array<{
    method: string;
    path: string;
  }>;
  const patchCalls = callsAfterPatch.filter(
    (c) => c.method === "PATCH" && c.path.startsWith("/interview/design/sessions/"),
  );
  expect(patchCalls.length).toBeGreaterThanOrEqual(1);

  // Export PNG locally in the browser without uploading anything.
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export PNG", exact: true }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/^url-shortener-[0-9a-f]{8}\.png$/);
  const downloadPath = await download.path();
  expect(downloadPath).not.toBeNull();
  const bytes = await readFile(downloadPath!);
  // PNG magic header: 0x89 0x50 0x4E 0x47
  expect(Array.from(bytes.subarray(0, 4))).toEqual([0x89, 0x50, 0x4e, 0x47]);
  await expect(page.getByTestId("design-export-status")).toContainText("locally in your browser");

  // Reload the page and restore the saved session from the Saved sessions picker.
  await page.reload();
  await expect(page.getByTestId("whiteboard-placeholder")).toBeVisible();
  const sessionsSelect = page.getByLabel("Saved sessions");
  await expect(sessionsSelect.locator("option")).toHaveCount(2);
  const savedOptionValue = await sessionsSelect.locator("option").nth(1).getAttribute("value");
  expect(savedOptionValue).toBeTruthy();

  await sessionsSelect.selectOption(savedOptionValue!);
  await expect(page.getByTestId("design-element-count")).toHaveText("1 shape");
  await expect(page.getByLabel("System-design prompt")).toHaveValue("url-shortener");
  await expect(page.getByLabel("Architecture notes")).toHaveValue(
    "Edge CDN -> API Gateway -> Redis cache -> Sharded Postgres\nRead/write ratio 100:1",
  );
  await expect(page.getByTestId("design-save-status")).toContainText("Saved");
});

test("guards late saves, guards stale loads, saves dirty boards before switch, and starts new session on prompt change", async ({
  page,
  request,
}) => {
  await page.goto("/interview/system-design");
  await page.getByRole("button", { name: "Open whiteboard" }).click();
  await expect(page.locator(".excalidraw canvas").first()).toBeVisible();

  const promptSelect = page.getByLabel("System-design prompt");
  const sessionsSelect = page.getByLabel("Saved sessions");
  const notesBox = page.getByLabel("Architecture notes");
  const newBoardBtn = page.getByRole("button", { name: "New board", exact: true });
  const saveNowBtn = page.getByRole("button", { name: "Save now", exact: true });

  // 1) Late save completion for Board A must NOT rebind or modify Board B.
  let releaseDelayedPost!: () => void;
  const delayedPostGate = new Promise<void>((resolve) => {
    releaseDelayedPost = resolve;
  });
  let postIntercepted = false;
  await page.route("**/api/interview/design/sessions", async (route) => {
    if (route.request().method() === "POST" && !postIntercepted) {
      postIntercepted = true;
      await delayedPostGate;
    }
    await route.continue();
  });

  await promptSelect.selectOption("url-shortener");
  await notesBox.fill("Board A delayed save");
  const delayedPostResponse = page.waitForResponse(
    (res) => res.url().includes("/api/interview/design/sessions") && res.request().method() === "POST",
  );
  await saveNowBtn.click();
  await expect(page.getByTestId("design-save-status")).toContainText("Saving");

  // Switch to a new board while Board A's POST is still in flight.
  await newBoardBtn.click();
  await expect(notesBox).toHaveValue("");
  await expect(page.getByTestId("design-session-id")).toHaveCount(0);
  await expect(page.getByTestId("design-save-status")).toContainText("Local board");

  // Release Board A's delayed POST and verify Board B stays unbound and untouched.
  releaseDelayedPost();
  await delayedPostResponse;
  await page.waitForTimeout(150);
  await expect(page.getByTestId("design-session-id")).toHaveCount(0);
  await expect(notesBox).toHaveValue("");
  await expect(page.getByTestId("design-save-status")).toContainText("Local board");
  await page.unroute("**/api/interview/design/sessions");

  // 2b) Unsaved edits are saved automatically before New board replaces the draft.
  await notesBox.fill("Unsaved draft preserved on switch");
  await expect(page.getByTestId("design-save-status")).toContainText("Unsaved changes");
  await newBoardBtn.click();
  await expect(notesBox).toHaveValue("");

  const callsAfterSwitch = (await (await request.get(`${apiOrigin}/__calls`)).json()) as Array<{
    method: string;
    path: string;
    body?: { notes?: string };
  }>;
  const savedPreserved = callsAfterSwitch.some(
    (c) =>
      c.method === "POST" &&
      c.path === "/interview/design/sessions" &&
      c.body?.notes === "Unsaved draft preserved on switch",
  );
  expect(savedPreserved).toBe(true);

  // 3) Changing the prompt on a saved session starts a new session rather than mutating in place.
  await page.reload();
  await expect(page.getByTestId("whiteboard-placeholder")).toBeVisible();
  await expect(sessionsSelect.locator("option")).toHaveCount(3);
  const firstSavedId = await sessionsSelect.locator("option").nth(1).getAttribute("value");
  expect(firstSavedId).toBeTruthy();
  await sessionsSelect.selectOption(firstSavedId!);
  await expect(page.getByTestId("design-session-id")).toBeVisible();
  await expect(promptSelect).toHaveValue("url-shortener");

  await promptSelect.selectOption("rate-limiter");
  await expect(page.getByTestId("design-session-id")).toHaveCount(0);
  await expect(notesBox).toHaveValue("");
  await expect(page.getByTestId("selected-prompt-card")).toContainText("Distributed Rate Limiter");

  await notesBox.fill("Rate limiter new session notes");
  await saveNowBtn.click();
  await expect(page.getByTestId("design-save-status")).toContainText("Saved");
  const newSessionId = await sessionsSelect.inputValue();
  expect(newSessionId).toBeTruthy();
  expect(newSessionId).not.toBe(firstSavedId);

  // Reloading the original session still shows its original prompt.
  await sessionsSelect.selectOption(firstSavedId!);
  await expect(promptSelect).toHaveValue("url-shortener");
  await expect(notesBox).toHaveValue("Unsaved draft preserved on switch");

  // 2a) Stale session load finishing after clicking New board must be ignored.
  let releaseDelayedGet!: () => void;
  const delayedGetGate = new Promise<void>((resolve) => {
    releaseDelayedGet = resolve;
  });
  let getIntercepted = false;
  await page.route("**/api/interview/design/sessions/*", async (route) => {
    if (route.request().method() === "GET" && !getIntercepted) {
      getIntercepted = true;
      await delayedGetGate;
    }
    await route.continue().catch(() => {});
  });

  const otherSavedId = await sessionsSelect.locator("option").nth(1).getAttribute("value");
  expect(otherSavedId).toBeTruthy();
  expect(otherSavedId).not.toBe(firstSavedId);
  await sessionsSelect.selectOption(otherSavedId!);
  await expect(page.getByTestId("design-save-status")).toContainText("Loading session");

  await newBoardBtn.click();
  await expect(notesBox).toHaveValue("");
  await expect(page.getByTestId("design-session-id")).toHaveCount(0);

  releaseDelayedGet();
  await page.waitForTimeout(300);
  await expect(notesBox).toHaveValue("");
  await expect(page.getByTestId("design-session-id")).toHaveCount(0);
  await page.unroute("**/api/interview/design/sessions/*");
});

test("AI review is off on load, sends nothing while off, shows the disclosure first, then feedback", async ({
  page,
  request,
}) => {
  type Call = { method: string; path: string; body?: Record<string, unknown> };
  const reviewCalls = async () =>
    ((await (await request.get(`${apiOrigin}/__calls`)).json()) as Call[]).filter((call) =>
      call.path.startsWith("/interview/design/review"),
    );
  await page.goto("/interview/system-design");
  await page.getByRole("button", { name: "Open whiteboard" }).click();
  await expect(page.locator(".excalidraw canvas").first()).toBeVisible();
  const reviewSwitch = page.getByRole("switch", { name: "AI review" });
  await expect(reviewSwitch).toHaveAttribute("aria-checked", "false");
  await expect(page.getByRole("button", { name: "Review", exact: true })).toHaveCount(0);
  await page.getByLabel("System-design prompt").selectOption("url-shortener");
  await page.getByLabel("Architecture notes").fill("API gateway -> Redis cache");
  expect(await reviewCalls()).toEqual([]);

  await reviewSwitch.click();
  const disclosure = page.getByRole("region", { name: "What the review sends" });
  await expect(disclosure).toContainText("the board as a picture, its colours or positions");
  await expect(disclosure).toContainText("stays here");
  await expect(page.getByRole("button", { name: "Review", exact: true })).toHaveCount(0);
  expect((await reviewCalls()).filter((call) => call.method === "POST")).toEqual([]);

  await disclosure.getByRole("button", { name: "Use Local model for board reviews" }).click();
  await page.getByRole("button", { name: "Review", exact: true }).click();
  const feedback = page.getByRole("region", { name: "Review feedback" });
  await expect(feedback).toContainText("Trade-offs");
  await expect(feedback).toContainText("Consistency against latency.");
  await expect(feedback.getByText("Data flow")).toHaveCount(0);

  const posts = (await reviewCalls()).filter((call) => call.method === "POST");
  expect(posts).toHaveLength(1);
  const body = posts[0].body ?? {};
  expect(body.prompt_id).toBe("url-shortener");
  expect(body.notes).toBe("API gateway -> Redis cache");
  expect(body.provider).toBe("local");
  expect(body.acknowledged).toBe(true);
  expect(Object.keys((body.scene ?? {}) as object)).toEqual(["elements"]);
});

test("loaded session stays Saved under 6x CPU throttle and re-stamped restore metadata, then dirties on real edit", async ({
  page,
}) => {
  await page.goto("/interview/system-design");
  await page.getByRole("button", { name: "Open whiteboard" }).click();
  await expect(page.locator(".excalidraw canvas").first()).toBeVisible();

  const promptSelect = page.getByLabel("System-design prompt");
  await promptSelect.selectOption("url-shortener");

  const drawRectangle = async (x1: number, y1: number, x2: number, y2: number) => {
    const canvas = page.locator(".excalidraw canvas.interactive");
    await expect(canvas).toBeVisible();
    const box = await canvas.boundingBox();
    expect(box).not.toBeNull();

    const rectTool = page.locator('label[title*="Rectangle"], button[aria-label*="Rectangle"]').first();
    if (await rectTool.isVisible()) {
      await rectTool.click();
    } else {
      await page.keyboard.press("2");
    }

    await page.mouse.move(box!.x + x1, box!.y + y1);
    await page.mouse.down();
    await page.mouse.move(box!.x + x2, box!.y + y2, { steps: 6 });
    await page.mouse.up();
  };

  await drawRectangle(140, 120, 280, 220);
  await expect(page.getByTestId("design-element-count")).toHaveText("1 shape");
  await page.getByLabel("Architecture notes").fill("Throttle restore check");
  await page.getByRole("button", { name: "Save now", exact: true }).click();
  await expect(page.getByTestId("design-save-status")).toContainText("Saved");

  // Reload, then throttle CPU 6x via CDP right before selecting the saved session
  // while also simulating stale/reordered Excalidraw bookkeeping keys on the loaded
  // scene so restore re-stamps them under slow-CPU timing.
  const cdp = await page.context().newCDPSession(page);
  let interceptedGets = 0;
  try {
    await page.route("**/api/interview/design/sessions/*", async (route) => {
      if (route.request().method() !== "GET") {
        await route.continue();
        return;
      }
      interceptedGets += 1;
      const response = await route.fetch();
      const json = (await response.json()) as {
        scene?: { elements?: Array<Record<string, unknown>>; appState?: Record<string, unknown> };
      };
      if (Array.isArray(json.scene?.elements)) {
        json.scene.elements = json.scene.elements.map((el) => {
          const rest = { ...el };
          delete rest.version;
          delete rest.versionNonce;
          delete rest.updated;
          delete rest.index;
          delete rest.seed;
          return Object.fromEntries(Object.entries(rest).reverse());
        });
      }
      if (json.scene?.appState) {
        delete json.scene.appState.gridSize;
      }
      await route.fulfill({ response, json });
    });

    await page.reload();
    await expect(page.getByTestId("whiteboard-placeholder")).toBeVisible();
    const sessionsSelect = page.getByLabel("Saved sessions");
    await expect(sessionsSelect.locator("option")).toHaveCount(2);
    const savedId = await sessionsSelect.locator("option").nth(1).getAttribute("value");
    expect(savedId).toBeTruthy();

    await cdp.send("Emulation.setCPUThrottlingRate", { rate: 6 });

    await sessionsSelect.selectOption(savedId!);
    await expect(page.getByTestId("design-element-count")).toHaveText("1 shape");
    await expect(page.locator(".excalidraw canvas.interactive")).toBeVisible();
    expect(interceptedGets).toBeGreaterThanOrEqual(1);
    // Wait past Excalidraw's async initialization and trigger a non-editing pointer hover
    // so any post-load onChange under 6x CPU throttle has definitely fired.
    const loadedBox = await page.locator(".excalidraw canvas.interactive").boundingBox();
    expect(loadedBox).not.toBeNull();
    // Click empty canvas (non-editing focus/selection) so Excalidraw flushes onChange
    // with the restored scene elements under 6x CPU throttle.
    await page.mouse.click(loadedBox!.x + 20, loadedBox!.y + 20);
    await page.waitForTimeout(1500);
    await expect(page.getByTestId("design-save-status")).toContainText("Saved");
    await expect(page.getByTestId("design-save-status")).not.toContainText("Unsaved changes");

    // Clicking New board under throttle also stays clean ("Local board"), never dirty.
    await page.getByRole("button", { name: "New board", exact: true }).click();
    await expect(page.getByTestId("design-element-count")).toHaveText("0 shapes");
    await page.waitForTimeout(500);
    await expect(page.getByTestId("design-save-status")).toContainText("Local board");
    await expect(page.getByTestId("design-save-status")).not.toContainText("Unsaved changes");

    // Reload the saved session again, confirm still Saved, then make a real canvas edit.
    await sessionsSelect.selectOption(savedId!);
    await expect(page.getByTestId("design-element-count")).toHaveText("1 shape");
    await page.waitForTimeout(600);
    await expect(page.getByTestId("design-save-status")).toContainText("Saved");

    await drawRectangle(340, 140, 480, 240);
    await expect(page.getByTestId("design-element-count")).toHaveText("2 shapes");
    await expect(page.getByTestId("design-save-status")).toContainText("Unsaved changes");
  } finally {
    await page.unroute("**/api/interview/design/sessions/*").catch(() => {});
    await cdp.send("Emulation.setCPUThrottlingRate", { rate: 1 }).catch(() => {});
  }
});
