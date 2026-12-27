import assert from "node:assert/strict";
import { test } from "node:test";
import { repeatWhileVisible } from "../src/lib/while-visible.ts";

const EVERY_MS = 10_000;

/** A page whose tab can be hidden and shown. */
function tab(visibilityState = "visible") {
  const page = Object.assign(new EventTarget(), { visibilityState });
  return {
    page,
    turn(next) {
      page.visibilityState = next;
      page.dispatchEvent(new Event("visibilitychange"));
    },
  };
}

function counted(context, visibilityState) {
  context.mock.timers.enable({ apis: ["setInterval"] });
  const { page, turn } = tab(visibilityState);
  const calls = [];
  const stop = repeatWhileVisible(() => calls.push(1), EVERY_MS, page);
  return { calls, turn, stop, wait: (ms) => context.mock.timers.tick(ms) };
}

test("checks at once and then on the timer while the tab is shown", (context) => {
  const { calls, wait } = counted(context);
  assert.equal(calls.length, 1);
  wait(EVERY_MS * 2);
  assert.equal(calls.length, 3);
});

test("makes no call while the tab is hidden, and one as soon as it is shown", (context) => {
  const { calls, turn, wait } = counted(context);
  turn("hidden");
  wait(EVERY_MS * 5);
  assert.equal(calls.length, 1);
  turn("visible");
  assert.equal(calls.length, 2);
  wait(EVERY_MS);
  assert.equal(calls.length, 3);
});

test("waits for a tab that opened in the background", (context) => {
  const { calls, turn, wait } = counted(context, "hidden");
  wait(EVERY_MS * 5);
  assert.equal(calls.length, 0);
  turn("visible");
  assert.equal(calls.length, 1);
});

test("a second shown event does not start a second timer", (context) => {
  const { calls, turn, wait } = counted(context);
  turn("visible");
  const before = calls.length;
  wait(EVERY_MS);
  assert.equal(calls.length, before + 1);
});

test("stops for good when told to", (context) => {
  const { calls, turn, stop, wait } = counted(context);
  stop();
  wait(EVERY_MS * 2);
  turn("hidden");
  turn("visible");
  assert.equal(calls.length, 1);
});
