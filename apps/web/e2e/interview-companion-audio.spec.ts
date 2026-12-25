import { expect, test } from "@playwright/test";

const apiOrigin = `http://127.0.0.1:${process.env.E2E_API_PORT ?? "18321"}`;

interface FakeCall {
  talk(on: boolean): void;
  end(): void;
  tracks: MediaStreamTrack[];
}
type CallWindow = Window & { call?: FakeCall };

/**
 * A tone in place of a tab. The page's own capture, worklet and uploads run on it,
 * but no browser picker, no real tab's sound and no speech model: it proves none of those.
 */
function fakeTab() {
  navigator.mediaDevices.getUserMedia = () => {
    throw new Error("The companion opened the microphone");
  };
  navigator.mediaDevices.getDisplayMedia = async () => {
    const context = new AudioContext();
    const tone = context.createOscillator();
    const volume = context.createGain();
    const out = context.createMediaStreamDestination();
    volume.gain.value = 0;
    tone.connect(volume).connect(out);
    tone.start();
    const [audio] = out.stream.getAudioTracks();
    const [video] = document.createElement("canvas").captureStream().getVideoTracks();
    Object.defineProperty(video, "label", { value: "Acme interview" });
    video.getSettings = () => ({ displaySurface: "browser" });
    (window as CallWindow).call = {
      talk: (on) => { volume.gain.value = on ? 0.4 : 0; },
      end: () => audio.dispatchEvent(new Event("ended")),
      tracks: [audio, video],
    };
    return new MediaStream([video, audio]);
  };
}

test("the heard path: pick a tab, read the words, suggest, automatic hints, pause, and the tab ending", async ({ page, request }) => {
  test.setTimeout(90_000);
  expect((await request.post(`${apiOrigin}/__reset`)).ok()).toBe(true);
  await request.post(`${apiOrigin}/applications`, { data: { url: "https://jobs.example.com/acme/platform" } });

  const errors: string[] = [];
  const elsewhere: string[] = [];
  const uploads: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (sent) => {
    const { hostname, pathname, protocol } = new URL(sent.url());
    if (protocol.startsWith("http") && hostname !== "127.0.0.1") elsewhere.push(sent.url());
    if (sent.method() === "PUT" && pathname.includes("/audio/")) uploads.push(pathname);
  });
  const talk = (on: boolean) => page.evaluate((value) => (window as CallWindow).call?.talk(value), on);
  const say = async () => {
    await talk(true);
    await page.waitForTimeout(1_200);
    await talk(false);
  };

  await page.addInitScript(fakeTab);
  await page.goto("/interview/companion");
  await page.getByLabel("Application").selectOption({ label: "jobs.example.com / acme / platform" });
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: "Start session" }).click();

  // Off until it is started, whatever the session is doing.
  const session = page.getByRole("region", { name: "Session" });
  const sound = page.getByRole("region", { name: "Call sound" });
  const box = page.getByRole("textbox", { name: "Question" });
  await expect(session).toContainText("Listening off");
  await expect(sound).toContainText("Off");
  expect(await page.evaluate(() => (window as CallWindow).call)).toBeUndefined();

  await sound.getByRole("button", { name: "Listen to a tab" }).click();
  await expect(sound).toContainText("Hearing");
  await expect(sound).toContainText("Acme interview");
  await expect(session).toContainText("You press Suggest.");
  const meter = sound.getByRole("meter", { name: "Sound level" });
  await expect(meter).toHaveAttribute("aria-valuenow", "0");
  expect(uploads).toEqual([]);

  // The words land in the box, can be changed, and are not looked up until asked.
  await talk(true);
  await expect.poll(async () => Number(await meter.getAttribute("aria-valuenow"))).toBeGreaterThan(50);
  await talk(false);
  await expect(box).toHaveValue("How have you used Kafka?");
  await page.waitForTimeout(500);
  await expect(page.getByRole("heading", { name: "How have you used Kafka?" })).toHaveCount(0);
  await box.fill("How have you used Kafka at work?");
  await box.press("Enter");
  await expect(page.getByRole("heading", { name: "How have you used Kafka at work?" })).toBeVisible();

  // With automatic hints, the next one is looked up on its own.
  await sound.getByRole("checkbox", { name: /^Automatic hints/ }).check();
  await say();
  await expect(page.getByRole("heading", { name: "What is your biggest weakness?" })).toBeVisible();
  await expect(box).toHaveValue("");

  // Pausing sends nothing and keeps the tab.
  await sound.getByRole("button", { name: "Pause listening" }).click();
  await expect(sound).toContainText("Not hearing");
  const sent = uploads.length;
  await say();
  expect(uploads.length).toBe(sent);
  await sound.getByRole("button", { name: "Resume listening" }).click();
  await expect(sound).toContainText("Hearing");

  // The tab ends: the page says so, lets go of it, and typing goes on.
  await page.evaluate(() => (window as CallWindow).call?.end());
  await expect(sound.getByRole("alert")).toContainText("The tab stopped sharing its sound");
  await expect(session).toContainText("Listening off");
  expect(await page.evaluate(() => (window as CallWindow).call?.tracks.map((track) => track.readyState))).toEqual(["ended", "ended"]);
  await box.fill("Are you authorized to work here?");
  await box.press("Enter");
  await expect(page.getByText("F-1 OPT, valid to June 2028")).toBeVisible();

  // Leaving the page while listening lets go too.
  await sound.getByRole("button", { name: "Listen to a tab" }).click();
  await expect(sound).toContainText("Hearing");
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  expect(await page.evaluate(() => (window as CallWindow).call?.tracks.map((track) => track.readyState))).toEqual(["ended", "ended"]);

  // Without the model there is nothing to start, and the page says why.
  await page.route("**/api/interview/companion/sessions/*/audio", (route) => route.fulfill({ json: { model: "base", installed: false } }));
  await page.reload();
  await expect(sound).toContainText("The speech model (base) is not on this Mac");
  await expect(sound.getByRole("button", { name: "Listen to a tab" })).toHaveCount(0);
  await expect(box).toBeEnabled();

  expect(errors).toEqual([]);
  expect(elsewhere).toEqual([]);
});
