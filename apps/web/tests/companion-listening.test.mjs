// The Companion's ears, over a fake browser and a fake decoder. A mocked track
// proves the wiring and the releases, not that a real tab's sound is captured.
import assert from "node:assert/strict";
import test from "node:test";

import { listenWith, sourceName } from "../src/lib/companion-listening.ts";
import { CompanionApiError } from "../src/lib/companion.ts";

class Track extends EventTarget {
  constructor(kind, settings = {}, label = "") {
    super();
    Object.assign(this, { kind, settings, label, readyState: "live", enabled: true });
  }

  getSettings() { return this.settings; }
  stop() { this.readyState = "ended"; }
  end() {
    this.stop();
    this.dispatchEvent(new Event("ended"));
  }
}

class Stream {
  constructor(tracks) { this.tracks = [...tracks]; }
  getTracks() { return [...this.tracks]; }
  getAudioTracks() { return this.tracks.filter(({ kind }) => kind === "audio"); }
  getVideoTracks() { return this.tracks.filter(({ kind }) => kind === "video"); }
  removeTrack(track) { this.tracks = this.tracks.filter((item) => item !== track); }
}

const settle = async () => {
  for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

/** Half a second of sound: five frames, each loud (1) or quiet (0). */
function chunk(...frames) {
  const samples = new Int16Array(8000);
  samples.forEach((_, i) => { samples[i] = frames[Math.floor(i / 1600)] ? (i % 2 ? 6000 : -6000) : 0; });
  return samples.buffer;
}
const TALK = [1, 1, 1, 1, 1];
const QUIET = [0, 0, 0, 0, 0];

function setup(t, config = {}) {
  const video = new Track("video", { displaySurface: config.surface ?? "browser" }, config.label ?? "Meet: Acme");
  const audio = new Track("audio");
  const heard = { states: [], names: [], levels: [], words: [], questions: [] };
  const calls = { load: 0, hear: [], drop: [] };
  const made = {};
  const node = () => ({ connect() {}, disconnect() { this.disconnected = true; }, gain: {} });

  t.mock.method(globalThis, "setTimeout", () => assert.fail("Listening should not start timers"));
  t.mock.method(globalThis, "setInterval", () => assert.fail("Listening should not start timers"));
  t.mock.method(globalThis, "fetch", () => assert.fail("Listening should only use the API it was given"));
  const replacements = {
    navigator: { mediaDevices: {
      getUserMedia: () => assert.fail("Listening should never open the microphone"),
      getDisplayMedia: async () => {
        if (config.error) throw config.error;
        const stream = new Stream(config.noAudio ? [video] : [video, audio]);
        return config.choose ? config.choose(stream) : stream;
      },
    } },
    MediaStream: Stream,
    AudioContext: class {
      constructor() { made.context = this; }
      audioWorklet = { addModule: async () => {} };
      createMediaStreamSource() { return node(); }
      createGain() { return node(); }
      async close() { this.closed = true; }
    },
    AudioWorkletNode: class {
      constructor() { made.worklet = this; }
      sent = [];
      port = { postMessage: (message) => this.sent.push(message), close() { this.closed = true; } };
      connect() {}
      disconnect() {}
    },
  };
  for (const [name, value] of Object.entries(replacements)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, value });
    t.after(() => {
      if (previous) Object.defineProperty(globalThis, name, previous);
      else delete globalThis[name];
    });
  }

  const source = listenWith({
    load: async (signal) => {
      calls.load += 1;
      return config.load?.(signal);
    },
    hear: async (utterance, seq, pcm, signal) => {
      calls.hear.push({ utterance, seq, bytes: pcm.byteLength, signal });
      return { text: await config.hear?.(calls.hear.length, signal, pcm, utterance) ?? "" };
    },
    drop: async (utterance) => { calls.drop.push(utterance); },
  });
  const events = {
    onState: (state, detail) => heard.states.push([state, detail]),
    onSource: (name) => heard.names.push(name),
    onLevel: (level) => heard.levels.push(level),
    onWords: (text) => heard.words.push(text),
    onQuestion: (text) => heard.questions.push(text),
  };
  return {
    source, audio, video, heard, calls, made,
    start: () => source.start(events),
    async play(...chunks) {
      for (const frames of chunks) {
        made.worklet.port.onmessage?.({ data: { type: "chunk", pcm: chunk(...frames), rms: 0, peak: 0 } });
        await settle();
      }
    },
    assertReleased() {
      assert.equal(audio.readyState, "ended");
      assert.equal(video.readyState, "ended");
      if (made.context) assert.equal(made.context.closed, true);
      if (made.worklet) {
        assert.equal(made.worklet.port.closed, true);
        assert.equal(made.worklet.port.onmessage, null);
      }
      assert.deepEqual(new Set(calls.drop), new Set(calls.hear.map(({ utterance }) => utterance)));
    },
  };
}

// 1. The source: its name, level and state.

test("says what it is doing, names the tab and shows its level", async (t) => {
  const env = setup(t);
  await env.start();
  await env.play(QUIET, TALK);

  assert.deepEqual(env.heard.states.map(([state]) => state), ["choosing", "listening"]);
  assert.deepEqual(env.heard.names, ["Meet: Acme"]);
  assert.equal(env.heard.levels[0], 0);
  assert.ok(env.heard.levels[1] > 0.5 && env.heard.levels[1] <= 1);
  env.source.stop();
});

test("an internal id is not shown as a tab's name", () => {
  assert.equal(sourceName({ surface: "browser", label: "web-contents-media-stream://9D80" }), "A browser tab");
  assert.equal(sourceName({ surface: "window", label: "window:1234:0" }), "A window");
  assert.equal(sourceName({ surface: "browser", label: "" }), "A browser tab");
  assert.equal(sourceName({ surface: "browser", label: "Acme: interview" }), "Acme: interview");
});

test("pausing hears nothing, holds nothing and keeps the tab; resuming asks for nothing", async (t) => {
  const env = setup(t, { hear: () => "How have you" });
  await env.start();
  await env.play(TALK);
  env.source.pause();

  assert.equal(env.audio.enabled, false);
  assert.equal(env.audio.readyState, "live");
  assert.deepEqual(env.calls.drop, [env.calls.hear[0].utterance]);
  await env.play(TALK);
  assert.equal(env.calls.hear.length, 1);
  assert.equal(env.made.worklet.sent.filter(({ type }) => type === "ack_chunk").length, 2);

  env.source.resume();
  assert.equal(env.audio.enabled, true);
  await env.play(TALK);
  assert.equal(env.calls.hear.length, 2);
  assert.notEqual(env.calls.hear[1].utterance, env.calls.hear[0].utterance);
  assert.deepEqual(env.heard.states.map(([state]) => state), ["choosing", "listening", "paused", "listening"]);
  env.source.stop();
  env.assertReleased();
});

// 2. Chunks: in order, one upload at a time, only while somebody talks.

test("sends nothing until somebody talks, then starts from just before the first word", async (t) => {
  const env = setup(t);
  await env.start();
  await env.play(QUIET, QUIET, QUIET);
  assert.equal(env.calls.hear.length, 0);

  await env.play(TALK, TALK);
  assert.deepEqual(env.calls.hear.map(({ seq, bytes }) => [seq, bytes]), [[0, 32000], [1, 16000]]);
  assert.equal(new Set(env.calls.hear.map(({ utterance }) => utterance)).size, 1);
  env.source.stop();
});

test("a slow model gets what arrived meanwhile in one upload, not a queue of them", async (t) => {
  const release = [];
  const env = setup(t, { hear: () => new Promise((resolve) => release.push(resolve)) });
  await env.start();
  await env.play(TALK, TALK, TALK, TALK, TALK, TALK, TALK);
  assert.equal(env.calls.hear.length, 1);
  assert.equal(env.made.worklet.sent.filter(({ type }) => type === "ack_chunk").length, 7);

  release[0]("so");
  await settle();
  assert.deepEqual(env.calls.hear.map(({ seq, bytes }) => [seq, bytes]), [[0, 16000], [1, 96000]]);
  env.source.stop();
});

test("a model that never answers holds back the capture instead of filling memory", async (t) => {
  const env = setup(t, { hear: () => new Promise(() => {}) });
  await env.start();
  await env.play(...Array.from({ length: 30 }, () => TALK));

  // One upload, twenty chunks waiting. The rest is unacknowledged, which stops the capture at four.
  assert.equal(env.made.worklet.sent.filter(({ type }) => type === "ack_chunk").length, 20);
  env.made.worklet.port.onmessage({ data: { type: "overrun" } });
  assert.match(env.heard.states.at(-1)[1], /could not keep up/);
  env.assertReleased();
});

// 3. Words: shown as they come, and one question when it ends.

test("a question is handed over once, after it ends, and its sound is dropped", async (t) => {
  const texts = ["How have you", "How have you used Kafka?", "How have you used Kafka?"];
  const env = setup(t, { hear: (n) => texts[Math.min(n, 3) - 1] });
  await env.start();
  await env.play(TALK, TALK, QUIET);
  assert.deepEqual(env.heard.questions, []);
  assert.deepEqual(env.heard.words, texts);

  await env.play(QUIET, QUIET);
  assert.deepEqual(env.heard.questions, ["How have you used Kafka?"]);
  assert.deepEqual(env.calls.drop, [env.calls.hear[0].utterance]);
  env.source.stop();
});

test("words said in a late upload are part of the question before it is handed over", async (t) => {
  const release = [];
  const env = setup(t, { hear: () => new Promise((resolve) => release.push(resolve)) });
  await env.start();
  await env.play(TALK, [1, 1, 1, 0, 0], QUIET, QUIET);
  release[0]("How have you used");
  await settle();
  assert.deepEqual(env.heard.questions, []);
  release[1]("How have you used Kafka?");
  await settle();
  assert.deepEqual(env.heard.questions, ["How have you used Kafka?"]);
  env.source.stop();
});

test("talk that is no question is shown but not handed over, and a long quiet starts afresh", async (t) => {
  const env = setup(t, { hear: () => "Thanks for joining us today." });
  await env.start();
  await env.play(TALK, ...Array.from({ length: 9 }, () => QUIET));
  assert.deepEqual(env.heard.questions, []);
  assert.equal(env.heard.words.at(-1), "Thanks for joining us today.");
  assert.equal(env.calls.drop.length, 1);

  await env.play(TALK);
  assert.equal(env.calls.hear.at(-1).seq, 0);
  assert.notEqual(env.calls.hear.at(-1).utterance, env.calls.hear[0].utterance);
  env.source.stop();
});

test("a question longer than the box keeps its end", async (t) => {
  const text = `${"well ".repeat(600)}how have you used Kafka?`;
  const env = setup(t, { hear: () => text });
  await env.start();
  await env.play(TALK, QUIET, QUIET, QUIET);
  assert.ok(env.heard.questions[0].length <= 2000);
  assert.ok(env.heard.questions[0].startsWith("well ") && env.heard.questions[0].endsWith("used Kafka?"));
  env.source.stop();
});

/**
 * Plays `[word, frames]` chunks to a decoder that answers as the API does: every
 * word of the utterance so far. Each chunk's first sample is its place in the
 * script. A slow decoder holds its answer to the chunk at `slowFrom` until the
 * one at `slowTo` has been said.
 */
async function questionsIn(t, script, { slowFrom = -1, slowTo = -1 } = {}) {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const said = new Map();
  const env = setup(t, {
    hear: async (_n, _signal, pcm, utterance) => {
      const samples = new Int16Array(pcm.buffer);
      const places = Array.from({ length: samples.length / 8000 }, (_, i) => samples[i * 8000]);
      said.set(utterance, [...(said.get(utterance) ?? []), ...places]);
      const text = said.get(utterance).map((place) => script[place][0]).filter(Boolean).join(" ");
      if (places.includes(slowFrom)) await gate;
      return text;
    },
  });
  await env.start();
  for (const [place, [, frames]] of script.entries()) {
    const pcm = chunk(...frames);
    new Int16Array(pcm)[0] = place;
    env.made.worklet.port.onmessage({ data: { type: "chunk", pcm, rms: 0, peak: 0 } });
    await settle();
    if (place === slowTo) {
      release();
      await settle();
    }
  }
  env.source.stop();
  return env.heard.questions;
}
const talk = (text) => text.split(" ").map((word) => [word, TALK]);
const pause = (chunks) => Array.from({ length: chunks }, () => ["", QUIET]);
const SCALE = "How do you scale queues?";
const CHOOSE = "Why did you choose Postgres for that?";

for (const [name, slow] of [["a fast", {}], ["a slow", { slowFrom: 0, slowTo: 9 }]]) {
  test(`${name} decode hands over two questions a second apart whole and in order`, async (t) => {
    const script = [...talk(SCALE), ...pause(2), ...talk(CHOOSE), ...pause(3)];
    assert.deepEqual(await questionsIn(t, script, slow), [SCALE, CHOOSE]);
  });
}

test("one slow decode over three questions still hands over each of them", async (t) => {
  const script = [...talk("Why Kafka?"), ...pause(2), ...talk("Why Go?"), ...pause(2), ...talk(CHOOSE), ...pause(3)];
  assert.deepEqual(await questionsIn(t, script, { slowFrom: 0, slowTo: 12 }), ["Why Kafka?", "Why Go?", CHOOSE]);
});

for (const [name, slow] of [["a fast", {}], ["a slow", { slowFrom: 0, slowTo: 9 }]]) {
  test(`${name} decode keeps a first word that starts in the chunk where the last question ends`, async (t) => {
    const script = [
      ...talk("How do you scale"), ["queues?", [1, 1, 1, 1, 0]], ...pause(1),
      ["Why", [0, 0, 1, 1, 1]], ...talk("did you choose Postgres for that?"), ...pause(3),
    ];
    assert.deepEqual(await questionsIn(t, script, slow), [SCALE, CHOOSE]);
  });
}

test("a last word too soft to count as talk is still in the question after a slow decode", async (t) => {
  const script = [...talk("How do you scale"), ["queues?", QUIET], ...pause(3)];
  assert.deepEqual(await questionsIn(t, script, { slowFrom: 3, slowTo: 6 }), [SCALE]);
});

test("a first word too soft to count as talk is still in the next question", async (t) => {
  const script = [...talk(SCALE), ...pause(2), ["Why", QUIET], ...talk("did you choose Postgres for that?"), ...pause(3)];
  assert.deepEqual(await questionsIn(t, script), [SCALE, CHOOSE]);
});

for (const [name, slow] of [["a fast", {}], ["a slow", { slowFrom: 0, slowTo: 8 }]]) {
  test(`${name} decode does not split talk that is no question from what follows it`, async (t) => {
    const script = [
      ...talk("We use Kafka here."), ...pause(2),
      ["How", [0, 0, 1, 1, 1]], ...talk("do you scale queues?"), ...pause(3),
    ];
    assert.deepEqual(await questionsIn(t, script, slow), [`We use Kafka here. ${SCALE}`]);
  });
}

// 4. Every way out lets go of the tracks, the sound and the work under way.

for (const [name, leave, last] of [
  ["stopping", ({ source }) => source.stop(), "listening"],
  ["the tab ending", ({ audio }) => audio.end(), "lost"],
]) {
  test(`${name} aborts the upload and releases everything, and nothing follows`, async (t) => {
    let answer;
    const env = setup(t, { hear: () => new Promise((resolve) => { answer = resolve; }) });
    await env.start();
    await env.play(TALK, TALK);
    leave(env);
    assert.equal(env.calls.hear[0].signal.aborted, true);
    env.assertReleased();

    answer("How have you used Kafka?");
    await settle();
    env.source.stop();
    assert.equal(env.calls.hear.length, 1);
    assert.deepEqual([env.heard.words, env.heard.questions], [[], []]);
    assert.equal(env.heard.states.at(-1)[0], last);
  });
}

test("stopping while the tab is being chosen lets go of what is chosen late", async (t) => {
  let choose;
  const env = setup(t, { choose: (stream) => new Promise((resolve) => { choose = () => resolve(stream); }) });
  const starting = env.start();
  env.source.stop();
  choose();
  await starting;
  assert.deepEqual(env.heard.states.map(([state]) => state), ["choosing"]);
  assert.equal(env.made.worklet, undefined);
  env.assertReleased();
});

test("a lost connection releases everything and says so", async (t) => {
  const env = setup(t, { hear: () => Promise.reject(new TypeError("Failed to fetch")) });
  await env.start();
  await env.play(TALK);
  assert.deepEqual(env.heard.states.at(-1), [
    "lost", "The connection to the app on this Mac was lost, so listening stopped.",
  ]);
  assert.equal(env.heard.levels.at(-1), 0);
  env.assertReleased();
});

test("the API's own reason is passed on", async (t) => {
  const env = setup(t, { hear: () => Promise.reject(new CompanionApiError("The session is paused.", 409, "invalid_state")) });
  await env.start();
  await env.play(TALK);
  assert.deepEqual(env.heard.states.at(-1), ["lost", "The session is paused."]);
  env.assertReleased();
});

// 5. Why nothing is heard, each in its own words.

for (const [name, config, said] of [
  ["denied", { error: new DOMException("no", "NotAllowedError") }, /cancelled or refused/],
  ["no sound in what was picked", { noAudio: true }, /shares no sound/],
  ["a whole screen", { surface: "monitor" }, /whole screen/],
]) {
  test(`says so: ${name}`, async (t) => {
    const env = setup(t, config);
    await env.start();
    assert.equal(env.heard.states.at(-1)[0], "lost");
    assert.match(env.heard.states.at(-1)[1], said);
    assert.equal(env.calls.hear.length, 0);
  });
}

test("a missing model stops the capture and sends no sound", async (t) => {
  const missing = new CompanionApiError("The local base speech model is unavailable.", 500, "internal_error");
  const env = setup(t, { load: () => Promise.reject(missing) });
  await env.start();
  await settle();
  assert.deepEqual(env.heard.states.at(-1), ["lost", "The local base speech model is unavailable."]);
  assert.equal(env.calls.load, 1);
  assert.equal(env.calls.hear.length, 0);
  env.assertReleased();
});
