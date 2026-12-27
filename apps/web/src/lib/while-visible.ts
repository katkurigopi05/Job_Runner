type Page = Pick<Document, "visibilityState" | "addEventListener" | "removeEventListener">;

/**
 * Run `check` now and every `everyMs`, but only while the tab is shown.
 *
 * A hidden tab makes no calls. Coming back runs `check` at once, so what the
 * tab showed when it was left is replaced instead of waiting out the timer.
 * Returns the function that stops it.
 */
export function repeatWhileVisible(check: () => void, everyMs: number, page: Page = document): () => void {
  let timer: ReturnType<typeof setInterval> | null = null;

  const pause = () => {
    if (timer !== null) clearInterval(timer);
    timer = null;
  };
  const follow = () => {
    pause();
    if (page.visibilityState !== "visible") return;
    check();
    timer = setInterval(check, everyMs);
  };

  follow();
  page.addEventListener("visibilitychange", follow);
  return () => {
    pause();
    page.removeEventListener("visibilitychange", follow);
  };
}
