// The Kokoro voice over a fake server, sound card, fallback voice and clock.
import assert from "node:assert/strict";
import { test } from "node:test";

import { createKokoroVoice, MAX_SPEECH_CHARS, SLOWEST_SOUND_MS } from "../src/lib/anyjob-kokoro.ts";

const tick = async () => {
  for (let i = 0; i < 8; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

function setup(t, { resume = async () => undefined, state = "running" } = {}) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const env = { voiceId: "af_heart", asked: [], played: [], stopped: [], starts: [], idles: 0, fallbackSaid: [], fallbackCancels: 0 };
  const context = {
    state, resume, destination: {},
    decodeAudioData: async (wav) => ({ text: wav, duration: 1 }),
    createBufferSource: () => {
      const source = {
        connect() {}, disconnect() {},
        start() { env.played.push(source.buffer.text); env.source = source; },
        stop() { env.stopped.push(source.buffer.text); },
      };
      return source;
    },
  };
  const voice = createKokoroVoice({
    voiceId: () => env.voiceId,
    ask: (id, text, signal) => new Promise((resolve, reject) => env.asked.push({
      id, text, signal, reject, answer: () => resolve(text),
    })),
    openSound: () => context,
    fallback: (events) => {
      env.fallback = events;
      return { say: (text) => env.fallbackSaid.push(text), cancel: () => { env.fallbackCancels += 1; } };
    },
  }, { onStart: (isAudible) => env.starts.push(isAudible), onIdle: () => { env.idles += 1; } });
  return { env, voice };
}

test("clauses are asked for at once and play in order when the second answer comes first", async (t) => {
  const { env, voice } = setup(t);
  voice.say("one");
  voice.say("two");
  assert.deepEqual(env.asked.map(({ text }) => text), ["one", "two"]);

  env.asked[1].answer();
  await tick();
  assert.deepEqual([env.played, env.starts], [[], []]);
  env.asked[0].answer();
  await tick();
  assert.deepEqual([env.played, env.starts], [["one"], [true]]);
  env.source.onended();
  await tick();
  assert.deepEqual(env.played, ["one", "two"]);
  assert.equal(env.idles, 0);
  env.source.onended();
  t.mock.timers.tick(60_000);
  assert.equal(env.idles, 1);
});

test("saying a readied clause uses the same server request", async (t) => {
  const { env, voice } = setup(t);
  voice.ready("What happened next?");
  assert.deepEqual(env.asked.map(({ text }) => text), ["What happened next?"]);
  env.asked[0].answer();
  await tick();
  assert.deepEqual([env.played, env.fallbackSaid, env.starts, env.idles], [[], [], [], 0]);

  voice.say("What happened next?");
  await tick();
  assert.deepEqual(env.asked.map(({ text }) => text), ["What happened next?"]);
  assert.deepEqual([env.played, env.starts], [["What happened next?"], [true]]);
});

test("saying different words makes a new request and plays only those words", async (t) => {
  const { env, voice } = setup(t);
  voice.ready("What happened next?");
  voice.say("Why did you change it?");
  assert.deepEqual(env.asked.map(({ text }) => text), ["What happened next?", "Why did you change it?"]);
  env.asked[0].answer();
  await tick();
  assert.deepEqual([env.played, env.fallbackSaid, env.starts], [[], [], []]);
  env.asked[1].answer();
  await tick();
  assert.deepEqual([env.played, env.starts], [["Why did you change it?"], [true]]);
});

test("dropping a draft aborts its in-flight sound and discards a late answer", async (t) => {
  const { env, voice } = setup(t);
  const clause = "What happened next?";
  voice.ready(clause);
  const [draft] = env.asked;
  assert.equal(draft.signal.aborted, false);

  voice.cancel();
  assert.equal(draft.signal.aborted, true);
  draft.answer();
  await tick();
  t.mock.timers.tick(SLOWEST_SOUND_MS);
  assert.deepEqual([env.played, env.fallbackSaid, env.starts, env.idles], [[], [], [], 0]);

  voice.say(clause);
  assert.deepEqual(env.asked.map(({ text }) => text), [clause, clause]);
  env.asked[1].answer();
  await tick();
  assert.deepEqual([env.played, env.starts], [[clause], [true]]);
});

test("cancel while waiting aborts every request, and a late answer never plays", async (t) => {
  const { env, voice } = setup(t);
  voice.say("one");
  voice.say("two");
  voice.cancel();
  assert.ok(env.asked.every(({ signal }) => signal.aborted));
  env.asked.forEach(({ answer }) => answer());
  await tick();
  t.mock.timers.tick(60_000);
  assert.deepEqual([env.played, env.fallbackSaid, env.starts, env.idles], [[], [], [], 0]);

  voice.say("three");
  env.asked[2].answer();
  await tick();
  assert.deepEqual(env.played, ["three"]);
});

test("cancel while playing stops the sound and drops what is waiting", async (t) => {
  const { env, voice } = setup(t);
  voice.say("one");
  voice.say("two");
  env.asked.forEach(({ answer }) => answer());
  await tick();
  voice.cancel();
  assert.deepEqual(env.stopped, ["one"]);
  assert.equal(env.source.onended, null);
  await tick();
  t.mock.timers.tick(60_000);
  assert.deepEqual([env.played, env.idles, env.fallbackCancels], [["one"], 0, 1]);
});

test("a clause that fails is said by the fallback, and the next one is not", async (t) => {
  const { env, voice } = setup(t);
  voice.say("one");
  voice.say("two");
  env.asked[0].reject(new Error("no"));
  env.asked[1].answer();
  await tick();
  assert.deepEqual([env.fallbackSaid, env.played], [["one"], []]);
  env.fallback.onStart(true);
  env.fallback.onIdle();
  await tick();
  assert.deepEqual([env.played, env.starts], [["two"], [true, true]]);
  env.source.onended();
  assert.equal(env.idles, 1);
});

test("an answer that takes too long is given up on", async (t) => {
  const { env, voice } = setup(t);
  voice.say("one");
  t.mock.timers.tick(SLOWEST_SOUND_MS);
  assert.deepEqual(env.fallbackSaid, ["one"]);
  assert.ok(env.asked[0].signal.aborted);
  env.asked[0].answer();
  await tick();
  assert.deepEqual(env.played, []);
});

test("a sound card that stays shut leaves the clause to the fallback", async (t) => {
  const { env, voice } = setup(t, { state: "suspended", resume: () => new Promise(() => undefined) });
  voice.say("one");
  env.asked[0].answer();
  await tick();
  t.mock.timers.tick(SLOWEST_SOUND_MS);
  assert.deepEqual([env.fallbackSaid, env.played, env.starts], [["one"], [], []]);
});

test("a sound that never reports its end does not keep the floor", async (t) => {
  const { env, voice } = setup(t);
  voice.say("one");
  env.asked[0].answer();
  await tick();
  t.mock.timers.tick(10_000);
  assert.equal(env.idles, 1);
});

test("the voice is read for each clause, and with none the fallback speaks", async (t) => {
  const { env, voice } = setup(t);
  voice.say("one");
  env.voiceId = "am_liam";
  voice.say("two");
  env.voiceId = null;
  voice.say("three");
  assert.deepEqual(env.asked.map(({ id }) => id), ["af_heart", "am_liam"]);
  env.asked.forEach(({ answer }) => answer());
  await tick();
  env.source.onended();
  await tick();
  env.source.onended();
  assert.deepEqual(env.fallbackSaid, ["three"]);
});

test("a clause over the server's limit is asked for in parts, with no word lost", (t) => {
  const { env, voice } = setup(t);
  const long = "stock count ".repeat(80).trim();
  voice.say(long);
  assert.ok(env.asked.length > 1 && env.asked.every(({ text }) => text.length <= MAX_SPEECH_CHARS));
  assert.equal(env.asked.map(({ text }) => text).join(" "), long);
});
