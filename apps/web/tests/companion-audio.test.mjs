import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

import { CompanionAudio } from "../src/lib/companion-audio.ts";

class Track extends EventTarget {
  constructor(kind, surface, label = "Interview tab") {
    super();
    this.kind = kind;
    this.surface = surface;
    this.label = label;
    this.readyState = "live";
  }

  getSettings() { return { displaySurface: this.surface }; }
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

const tick = () => new Promise((resolve) => setImmediate(resolve));

function setup(t, config = {}) {
  const video = new Track("video", config.surface ?? "browser", config.label);
  const audio = new Track("audio");
  const stream = new Stream(config.noAudio ? [video] : [video, audio]);
  const states = [];
  const chunks = [];
  const nodes = [];
  const sent = [];
  const permission = new EventTarget();
  permission.state = "granted";
  let captureOptions;
  const instances = {};
  const node = () => {
    const item = { connect() {}, disconnect() { item.disconnected = true; } };
    nodes.push(item);
    return item;
  };

  t.mock.method(globalThis, "setTimeout", () => assert.fail("Capture should not schedule timers"));
  const replacements = {
    navigator: { mediaDevices: {
      getUserMedia: () => assert.fail("Capture should never open the microphone"),
      getDisplayMedia: async (options) => {
        captureOptions = options;
        if (config.error) throw config.error;
        return config.choose ? config.choose(stream) : stream;
      },
    } },
    MediaStream: Stream,
    AudioContext: class {
      constructor() { instances.context = this; }
      audioWorklet = { addModule: config.addModule ?? (async () => {}) };
      createMediaStreamSource(input) {
        assert.deepEqual(input.getTracks(), [audio]);
        assert.equal(video.readyState, "ended");
        assert.equal(audio.readyState, "live");
        return node();
      }
      createGain() { return Object.assign(node(), { gain: {} }); }
      async close() { this.closed = true; }
    },
    AudioWorkletNode: class {
      constructor() { instances.worklet = this; }
      port = {
        postMessage(message) { sent.push(message); },
        close() { this.closed = true; },
      };
      connect() {}
      disconnect() { this.disconnected = true; }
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

  const capture = new CompanionAudio({
    acceptsSource: ({ label }) => label === "Interview tab",
    onChunk: config.onChunk ?? ((chunk) => { chunks.push(chunk); }),
    onState: (state) => states.push(state),
    permission,
  });
  return {
    audio, video, stream, capture, states, chunks, sent, permission,
    get captureOptions() { return captureOptions; },
    get worklet() { return instances.worklet; },
    assertReleased() {
      assert.equal(audio.readyState, "ended");
      const { context, worklet } = instances;
      assert.equal(context.closed, true);
      if (worklet) {
        assert.equal(worklet.port.closed, true);
        assert.equal(worklet.disconnected, true);
        assert.equal(worklet.port.onmessage, null);
      }
      for (const item of nodes) assert.equal(item.disconnected, true);
    },
  };
}

for (const surface of ["browser", "window"]) {
  test(`drops video immediately and delivers ordered PCM from a ${surface}`, async (t) => {
    const env = setup(t, { surface });
    await env.capture.start();
    assert.equal(env.captureOptions.audio, true);
    assert.deepEqual(env.stream.getTracks(), [env.audio]);
    assert.deepEqual(env.states, ["choosing", "capturing"]);
    const pcm = new ArrayBuffer(16000);
    env.worklet.port.onmessage({ data: { type: "chunk", pcm } });
    env.worklet.port.onmessage({ data: { type: "chunk", pcm } });
    await tick();
    assert.deepEqual(env.chunks.map(({ seq }) => seq), [0, 1]);
    assert.equal(env.chunks[0].pcm.buffer, pcm);
    assert.equal(env.sent.filter(({ type }) => type === "ack_chunk").length, 2);
    env.capture.stop();
    env.assertReleased();
    assert.equal(env.states.at(-1), "idle");
  });
}

for (const [state, config] of [
  ["wrong-source", { surface: "monitor" }],
  ["wrong-source", { label: "Unrelated tab" }],
  ["no-audio", { noAudio: true }],
  ["permission-denied", { error: new DOMException("Denied", "NotAllowedError") }],
]) {
  test(`reports ${state} for ${Object.keys(config)[0]}`, async (t) => {
    const env = setup(t, config);
    await env.capture.start();
    assert.deepEqual(env.states, ["choosing", state]);
    if (!config.error) assert.equal(env.video.readyState, "ended");
    if (!config.error && !config.noAudio) assert.equal(env.audio.readyState, "ended");
  });
}

for (const [state, end] of [
  ["track-ended", ({ audio }) => audio.end()],
  ["permission-revoked", ({ permission }) => {
    permission.state = "denied";
    permission.dispatchEvent(new Event("change"));
  }],
  ["overrun", ({ worklet }) => worklet.port.onmessage({ data: { type: "overrun" } })],
]) {
  test(`releases an active capture on ${state}`, async (t) => {
    const env = setup(t);
    await env.capture.start();
    end(env);
    assert.equal(env.states.at(-1), state);
    env.assertReleased();
  });
}

test("stopping while the picker is open disposes of the late stream", async (t) => {
  let choose;
  const env = setup(t, { choose: (stream) => new Promise((resolve) => {
    choose = () => resolve(stream);
  }) });
  const pending = env.capture.start();
  env.capture.stop();
  choose();
  await pending;
  assert.deepEqual(env.states, ["choosing", "idle"]);
  assert.equal(env.audio.readyState, "ended");
  assert.equal(env.video.readyState, "ended");
});

test("stop aborts delivery and drops queued audio", async (t) => {
  const signals = [];
  let resolve;
  const env = setup(t, { onChunk: (_chunk, signal) => {
    signals.push(signal);
    return new Promise((done) => { resolve = done; });
  } });
  await env.capture.start();
  for (let i = 0; i < 2; i += 1) {
    env.worklet.port.onmessage({ data: { type: "chunk", pcm: new ArrayBuffer(16000) } });
  }
  await tick();
  env.capture.stop();
  assert.equal(signals[0].aborted, true);
  resolve();
  await tick();
  assert.equal(signals.length, 1);
  assert.equal(env.sent.filter(({ type }) => type === "ack_chunk").length, 0);
  env.assertReleased();
});

test("worklet caps pending chunks and keeps s16le mono PCM at 16 kHz", () => {
  let Processor;
  const sent = [];
  const file = new URL("../public/interview-live/pcm-worklet.js", import.meta.url);
  vm.runInNewContext(readFileSync(file, "utf8"), {
    sampleRate: 48000,
    AudioWorkletProcessor: class {
      port = { postMessage: (message) => sent.push(message) };
    },
    registerProcessor: (_name, implementation) => { Processor = implementation; },
  });
  const processor = new Processor({ processorOptions: { chunkSamples: 8000, maxPendingChunks: 2 } });
  processor.port.onmessage({ data: { type: "set_mode", mode: "listening" } });
  const block = [[new Float32Array(128).fill(-0.5)]];
  for (let i = 0; i < 188; i += 1) processor.process(block);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].pcm.byteLength, 16000);
  assert.equal(new DataView(sent[0].pcm).getInt16(0, true), -16384);
  processor.port.onmessage({ data: { type: "ack_chunk" } });
  for (let i = 0; i < 800; i += 1) processor.process(block);
  assert.deepEqual(sent.map(({ type }) => type), ["chunk", "chunk", "chunk", "overrun"]);
});
