// One practice over a fake server, voice, microphone and clock.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

import { readLine } from "../src/lib/anyjob-api.ts";
import { AnyJobTalk } from "../src/lib/anyjob-talk.ts";

const tick = async (times = 12) => {
  for (let i = 0; i < times; i += 1) await new Promise((resolve) => setImmediate(resolve));
};
const ANSWER = "I moved the stock counts to a scanner.";
const JOB = { id: "one", snapshot_id: "job-1", snapshot: { language: "English" }, role_map: { skills: [] }, detail: "" };
const turn = (seq, text, over = {}) =>
  ({ snapshot_id: "job-1", seq, move: seq ? "probe" : "open", text, because: seq ? "a scanner" : "", skill_id: null, ...over });

/** A server whose replies are written by the test, line by line. */
function setup({ commit = async () => undefined, ports = {}, isAudible = true } = {}) {
  const env = { ports, clock: 1000, asked: [], commits: [], ended: [], said: [], cancels: 0, heard: [], modes: [], flushes: 0, stops: 0 };
  let voiceEvents;
  let options;
  const api = {
    read: async () => JOB,
    end: async (id) => { env.ended.push(id); },
    commit: async (id, seq, revision) => { env.commits.push([seq, revision]); await commit(seq); },
    hear: (_id, answerId, seq) => new Promise((resolve, reject) => env.heard.push({
      answerId, seq, reject, resolve: (said) => { env.words = said.text; resolve(said); },
    })),
    heard: async () => ({ text: env.words }),
    async *reply(_id, asked, signal) {
      const lines = [];
      let wake = () => {};
      env.asked.push({
        ...asked,
        signal,
        send: (...more) => { lines.push(...more); wake(); },
      });
      signal.addEventListener("abort", () => wake());
      for (;;) {
        while (lines.length) {
          const line = lines.shift();
          if (line === null) return;
          yield line;
        }
        if (signal.aborted) throw new DOMException("Aborted", "AbortError");
        await new Promise((resolve) => { wake = resolve; });
      }
    },
  };
  const talk = new AnyJobTalk(JOB, {
    ...env.ports,
    api,
    now: () => env.clock,
    newId: () => `answer-${(env.ids = (env.ids ?? 0) + 1)}`,
    createVoice: (_language, events) => {
      voiceEvents = events;
      env.startSound = () => events.onStart(isAudible);
      return { say: (text) => { env.said.push(text); if (!env.isVoiceSlow) env.startSound(); }, cancel: () => { env.cancels += 1; } };
    },
    createAudio: () => {
      let mode = "idle";
      return {
        start: async (given) => { options = given; },
        setMode: (next) => { mode = next; env.modes.push(next); },
        getMode: () => mode,
        flush: async () => { env.flushes += 1; env.onFlush?.(); },
        stop: async () => { env.stops += 1; },
      };
    },
  });
  env.talk = talk;
  env.view = () => talk.getView();
  env.idle = () => voiceEvents.onIdle();
  env.frame = (speaking, at) => { env.clock = at; options.onFrame({ speaking, at }); };
  env.chunk = () => options.onChunk(new Uint8Array(4));
  /** The whole reply to the newest request. */
  env.reply = async (text, over) => {
    const asked = env.asked.at(-1);
    const { seq, revision } = asked;
    asked.send({ type: "words", seq, revision, text }, { type: "done", seq, revision, turn: turn(seq, text, over) }, null);
    await tick();
  };
  env.open = async () => {
    talk.open();
    await tick();
    await env.reply("Tell me about your last job.");
    env.idle();
  };
  return env;
}

test("asks for the opening as seq 0, then follows up on a typed answer and shows why", async () => {
  const env = setup();
  await env.open();
  assert.deepEqual([env.asked[0].seq, env.asked[0].revision, env.asked[0].text], [0, 0, ""]);
  assert.equal(env.view().status, "listening");

  env.clock = 5000;
  env.talk.answer(ANSWER);
  await tick();
  assert.deepEqual([env.asked[1].seq, env.asked[1].text], [1, ANSWER]);
  env.clock = 5800;
  await env.reply("How did you check the scanner was right?");
  assert.deepEqual(env.commits.map(([seq]) => seq), [0, 1]);
  const [, exchange] = env.view().exchanges;
  assert.equal(exchange.because, "a scanner");
  assert.equal(exchange.responseMs, 800);
  assert.equal(exchange.isTyped, true);
});

test("the commit is sent only once the first sound has begun", async () => {
  const env = setup();
  await env.open();
  env.talk.answer(ANSWER);
  await tick();
  assert.equal(env.commits.length, 1);
  const { seq, revision, send } = env.asked[1];
  env.isVoiceSlow = true;
  send({ type: "words", seq, revision, text: "How did you check it? And " });
  await tick();
  assert.equal(env.commits.length, 1, "the words are here, and nothing was heard yet");
  env.startSound();
  await tick();
  assert.deepEqual(env.commits[1], [seq, revision]);
});

test("someone who goes on before the first sound was not answered yet", async () => {
  const env = setup();
  await env.open();
  env.talk.answer(ANSWER);
  await tick();
  const { seq, revision, send, signal } = env.asked[1];
  env.isVoiceSlow = true;
  send({ type: "words", seq, revision, text: "How did you check it? And " });
  await tick();
  env.talk.answer("Then I counted again.");
  await tick();
  assert.equal(signal.aborted, true);
  assert.equal(env.commits.length, 1);
  assert.deepEqual([env.asked[2].seq, env.asked[2].text], [seq, `${ANSWER} Then I counted again.`]);
  assert.equal(env.view().exchanges.length, 2, "no reply is shown as cut off");
});

test("a pause sends the unfinished chunk and asks with the newest transcript", async () => {
  const env = setup();
  await env.open();
  await env.talk.startMicrophone();
  env.frame(true, 2000);
  env.chunk();
  await tick();
  env.heard[0].resolve({ seq: 0, text: "I moved the stock" });
  await tick();
  env.onFlush = () => env.chunk();
  env.frame(false, 2100);
  env.frame(false, 2350);
  await tick();
  assert.equal(env.flushes, 1);
  assert.equal(env.asked.length, 1, "it waits for the words");
  env.frame(false, 2600);
  assert.equal(env.view().status, "listening", "the pause is not confirmed while waiting");
  env.heard[1].resolve({ seq: 1, text: ANSWER });
  await tick();
  assert.equal(env.asked.length, 2);
  assert.equal(env.asked[1].text, ANSWER);
  assert.equal(env.flushes, 1);
});

test("a transcript that never comes holds the reply for 700 ms at most", async () => {
  const env = setup();
  await env.open();
  await env.talk.startMicrophone();
  env.frame(true, 2000);
  env.chunk();
  await tick();
  env.heard[0].resolve({ seq: 0, text: ANSWER });
  await tick();
  env.onFlush = () => env.chunk();
  env.frame(false, 2100);
  const began = performance.now();
  env.frame(false, 2350);
  while (env.asked.length < 2 && performance.now() - began < 1000) await tick(1);
  assert.equal(env.asked.length, 2);
  assert.ok(performance.now() - began >= 690 && performance.now() - began < 950);
});

test("talking on before the pause holds aborts the draft and keeps the same seq", async () => {
  const env = setup();
  await env.open();
  await env.talk.startMicrophone();
  env.frame(true, 2000);
  env.chunk();
  await tick();
  env.heard[0].resolve({ seq: 0, text: ANSWER });
  await tick();
  env.frame(false, 2100);
  env.frame(false, 2350);
  await tick();
  assert.equal(env.asked.length, 2);
  env.frame(true, 2400);
  assert.equal(env.asked[1].signal.aborted, true);
  env.frame(false, 2500);
  env.frame(false, 2750);
  await tick();
  assert.equal(env.asked[2].seq, 1);
  assert.ok(env.asked[2].revision > env.asked[1].revision);
  assert.equal(env.commits.length, 1);
});

test("an answer cut off before any reply came is put in front of the next one", async () => {
  const env = setup();
  await env.open();
  env.talk.answer(ANSWER);
  await tick();
  env.talk.answer("It took two weeks.");
  await tick();
  assert.equal(env.asked[1].signal.aborted, true);
  assert.deepEqual([env.asked[2].seq, env.asked[2].text], [1, `${ANSWER} It took two weeks.`]);
  assert.equal(env.view().exchanges.length, 2);
});

test("talking over a reply that has begun stops it and answers it as the next seq", async () => {
  const env = setup();
  await env.open();
  env.talk.answer(ANSWER);
  await tick();
  const { seq, revision, send, signal } = env.asked[1];
  send({ type: "words", seq, revision, text: "How did you check it? And " });
  await tick();
  env.talk.answer("Let me say how I checked it.");
  await tick();
  assert.equal(signal.aborted, true);
  assert.deepEqual([env.asked[2].seq, env.asked[2].text], [2, "Let me say how I checked it."]);
  assert.equal(env.view().exchanges[1].isCut, true);
});

test("lines for another seq, revision or job are neither shown nor spoken", async () => {
  const env = setup();
  await env.open();
  const spoken = env.said.length;
  env.talk.answer(ANSWER);
  await tick();
  const { seq, revision, send } = env.asked[1];
  const text = "This belongs to somebody else entirely.";
  send(
    { type: "words", seq: seq + 1, revision, text },
    { type: "words", seq, revision: revision - 1, text },
    { type: "done", seq, revision, turn: turn(seq, text, { snapshot_id: "job-2" }) },
    null,
  );
  await tick();
  assert.equal(env.said.length, spoken);
  assert.equal(env.commits.length, 1);
  assert.doesNotMatch(JSON.stringify(env.view().exchanges), /somebody else/);
  assert.match(env.view().error, /stopped early/);
  assert.equal(env.view().heard, ANSWER, "the answer is kept, to be sent again");
});

test("closing stops the voice and the model, ends the session, and drops what comes late", async () => {
  const env = setup();
  await env.open();
  await env.talk.startMicrophone();
  env.talk.answer(ANSWER);
  await tick();
  const before = env.view();
  const spoken = env.said.length;
  await env.talk.close();
  assert.ok(env.cancels > 0);
  assert.equal(env.stops, 1);
  assert.equal(env.asked[1].signal.aborted, true);
  assert.deepEqual(env.ended, ["one"]);
  await env.reply("Too late.");
  assert.equal(env.said.length, spoken);
  assert.equal(env.view(), before);
});

test("a failed opening can be asked again under a higher revision", async () => {
  const env = setup();
  env.talk.open();
  await tick();
  env.asked[0].send({ type: "error", message: "The notebook is not connected." });
  await tick();
  assert.match(env.view().error, /not connected/);
  assert.equal(env.view().canAnswer, false);
  env.talk.open();
  await tick();
  assert.equal(env.asked[1].seq, 0);
  assert.ok(env.asked[1].revision > 0);
  await env.reply("Hello.");
  assert.equal(env.view().canAnswer, true);
});

test("a refused commit keeps the answer and the same seq", async () => {
  const env = setup({ commit: async (seq) => { if (seq === 1) throw new Error("A newer answer replaced this one."); } });
  await env.open();
  env.talk.answer(ANSWER);
  await tick();
  await env.reply("How did you check it was right?");
  assert.equal(env.view().heard, ANSWER);
  env.talk.answer("");
  await tick();
  assert.deepEqual([env.asked[2].seq, env.asked[2].text], [1, ANSWER]);
});

test("the round ends once the closing words have been played", async () => {
  const env = setup();
  await env.open();
  env.talk.answer(ANSWER);
  await tick();
  await env.reply("Thank you, that is all.", { move: "close" });
  assert.equal(env.view().status, "speaking");
  env.idle();
  assert.equal(env.view().status, "finished");
});

test("a line that is not one of the three kinds is refused", () => {
  assert.throws(() => readLine("<html>"), /could not be read/);
  assert.throws(() => readLine("null"), /could not be read/);
  assert.throws(() => readLine('{"type":"done","seq":1,"revision":1}'), /could not be read/);
  assert.equal(readLine('{"type":"words","seq":1,"revision":2,"text":"Hi"}').text, "Hi");
});

function makeWorklet(processorOptions) {
  let Processor;
  const sent = [];
  const scope = {
    currentTime: 0,
    sampleRate: 16000,
    AudioWorkletProcessor: class { port = { postMessage: (message) => sent.push(message) }; },
    registerProcessor: (_name, implementation) => { Processor = implementation; },
  };
  vm.runInNewContext(readFileSync(new URL("../public/interview-live/pcm-worklet.js", import.meta.url), "utf8"), scope);
  const processor = new Processor({ processorOptions });
  return {
    sent,
    mode: (mode) => processor.port.onmessage({ data: { type: "set_mode", mode } }),
    flush: () => processor.port.onmessage({ data: { type: "flush" } }),
    play: (ms, volume) => {
      for (let i = 0; i < ms / 10; i += 1) {
        processor.process([[new Float32Array(160).fill(volume)]]);
        scope.currentTime += 0.01;
      }
    },
  };
}

test("with frames the worklet dates each one and never ends the answer itself", () => {
  const worklet = makeWorklet({ frames: true });
  worklet.mode("listening");
  worklet.play(600, 0);
  worklet.play(500, 0.4);
  worklet.play(2000, 0);
  const frames = worklet.sent.filter(({ type }) => type === "frame");
  assert.equal(worklet.sent.some(({ type }) => type === "end_of_speech"), false);
  const lastLoud = frames.findLastIndex(({ speaking }) => speaking);
  assert.ok(Math.abs(frames[lastLoud + 1].time - 1.1) < 0.011, `${frames[lastLoud + 1].time}`);
});

test("without frames the worklet still ends the answer and sends no frame messages", () => {
  const worklet = makeWorklet({});
  worklet.mode("listening");
  worklet.play(600, 0);
  worklet.play(500, 0.4);
  worklet.play(2000, 0);
  const types = worklet.sent.map(({ type }) => type);
  assert.ok(types.includes("end_of_speech"));
  assert.equal(types.includes("frame"), false);
});

test("the words that cut in on a reply are kept, and a quiet reply sends nothing", () => {
  const worklet = makeWorklet({ frames: true });
  worklet.mode("barge_in");
  worklet.play(3000, 0);
  worklet.play(350, 0.4);
  assert.equal(worklet.sent.some(({ type }) => type === "chunk"), false);
  assert.equal(worklet.sent.findLast(({ type }) => type === "frame").speaking, true);
  worklet.mode("listening");
  worklet.flush();
  const chunk = worklet.sent.find(({ type }) => type === "chunk");
  assert.ok(chunk.pcm.byteLength >= 0.35 * 16000 * 2);
});

test("in an exam a silent voice is a fault, unless this computer has none for the language", async () => {
  for (const [hasVoice, expected] of [[true, [["voice", 0]]], [false, []]]) {
    const faults = [];
    const env = setup({
      isAudible: false,
      ports: { hasVoice: () => hasVoice, onExamFault: (kind, ask) => faults.push([kind, ask?.seq]) },
    });
    env.talk.open();
    await tick();
    await env.reply("What do you do when a box is missing from the shelf?");
    assert.deepEqual(faults, expected, `hasVoice ${hasVoice}`);
    env.talk.detach();
  }
});
