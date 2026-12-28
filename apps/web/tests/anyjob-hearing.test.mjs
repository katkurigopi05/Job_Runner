import assert from "node:assert/strict";
import test from "node:test";
import { AnswerHearing } from "../src/lib/anyjob-hearing.ts";

const CHUNK = new Uint8Array(4);

test("the whole answer is asked for once every chunk has been sent", async () => {
  const order = [];
  const texts = [];
  const hearing = new AnswerHearing({
    newId: () => "a1",
    send: async (_id, seq) => { order.push(`sent ${seq}`); return { text: "I moved" }; },
    words: async (id, ms) => { order.push(`asked ${id}`); assert.ok(ms <= 500); return { text: "I moved the stock" }; },
    onText: (_id, text) => texts.push(text),
    onError: assert.fail,
  });
  hearing.add(CHUNK, true);
  hearing.add(CHUNK, true);

  await hearing.settled(500);

  assert.deepEqual(order, ["sent 0", "sent 1", "asked a1"]);
  assert.equal(texts.at(-1), "I moved the stock");
});

test("a listener that is too slow does not hold the reply up", async () => {
  const hearing = new AnswerHearing({
    newId: () => "a1",
    send: async () => ({ text: "" }),
    words: () => new Promise(() => {}),
    onText: () => {},
    onError: assert.fail,
  });
  hearing.add(CHUNK, true);
  const started = Date.now();

  await hearing.settled(40);

  assert.ok(Date.now() - started < 400);
});
