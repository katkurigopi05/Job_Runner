import { test as base } from "@playwright/test";

export * from "@playwright/test";

/**
 * Every test runs without the computer's own voice. Muting the browser does not mute
 * it, so a page that falls back to it would read aloud to whoever sits nearby. A test
 * that needs a voice puts its own stand-in over this one.
 */
export const test = base.extend({
  context: async ({ context }, provide) => {
    await context.addInitScript(() => {
      const silent = Object.assign(new EventTarget(), {
        speaking: false,
        pending: false,
        paused: false,
        onvoiceschanged: null,
        getVoices: () => [],
        speak: () => {},
        cancel: () => {},
        pause: () => {},
        resume: () => {},
      });
      Object.defineProperty(window, "speechSynthesis", { configurable: true, value: silent });
    });
    await provide(context);
  },
});
