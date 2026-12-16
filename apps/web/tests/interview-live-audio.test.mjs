// Unit tests for LiveAudioController teardown races/leaks and AnswerAudioUploadQueue
// head-of-line resend & loss reporting (independent review findings 1-3).
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { AnswerAudioUploadQueue } from "../src/components/interview-live/audio-upload-queue.ts";
import { LiveAudioController } from "../src/lib/interview-live-audio.ts";
import {
  InterviewLiveApiError,
  isAudioChunkConflict,
  isRetryableAudioError,
  uploadAudioChunkWithRetry,
} from "../src/lib/interview-live.ts";

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function fakeStream() {
  const track = {
    stopped: false,
    stop() {
      this.stopped = true;
    },
  };
  return {
    track,
    stream: {
      getTracks() {
        return [track];
      },
    },
  };
}

async function withMockBrowserAudio(mocks, fn) {
  const origNav = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const origAudioCtx = Object.getOwnPropertyDescriptor(globalThis, "AudioContext");
  const origWorkletNode = Object.getOwnPropertyDescriptor(globalThis, "AudioWorkletNode");

  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: {
      mediaDevices: {
        getUserMedia: mocks.getUserMedia,
      },
    },
  });
  Object.defineProperty(globalThis, "AudioContext", {
    configurable: true,
    value: mocks.AudioContext,
  });
  Object.defineProperty(globalThis, "AudioWorkletNode", {
    configurable: true,
    value: mocks.AudioWorkletNode,
  });

  try {
    await fn();
  } finally {
    if (origNav) Object.defineProperty(globalThis, "navigator", origNav);
    else delete globalThis.navigator;
    if (origAudioCtx) Object.defineProperty(globalThis, "AudioContext", origAudioCtx);
    else delete globalThis.AudioContext;
    if (origWorkletNode) Object.defineProperty(globalThis, "AudioWorkletNode", origWorkletNode);
    else delete globalThis.AudioWorkletNode;
  }
}

function makeAudioClasses(hooks = {}) {
  const contexts = [];

  class FakeAudioContext {
    constructor() {
      this.state = "running";
      this.destination = {};
      this.closed = false;
      this.sourceDisconnected = false;
      this.sinkDisconnected = false;
      this.audioWorklet =
        hooks.hasAudioWorklet === false
          ? undefined
          : {
              addModule: hooks.addModule ?? (async () => undefined),
            };
      contexts.push(this);
    }
    async resume() {
      this.state = "running";
    }
    async close() {
      this.closed = true;
      this.state = "closed";
    }
    createMediaStreamSource() {
      const ctx = this;
      return {
        connect() {},
        disconnect() {
          ctx.sourceDisconnected = true;
        },
      };
    }
    createGain() {
      const ctx = this;
      return {
        gain: { value: 1 },
        connect() {},
        disconnect() {
          ctx.sinkDisconnected = true;
        },
      };
    }
  }

  class FakeAudioWorkletNode {
    constructor() {
      if (hooks.workletNodeThrows) {
        throw hooks.workletNodeThrows;
      }
      this.port = {
        onmessage: null,
        postMessage() {},
      };
      this.disconnected = false;
    }
    connect() {}
    disconnect() {
      this.disconnected = true;
    }
  }

  return { contexts, FakeAudioContext, FakeAudioWorkletNode };
}

describe("Finding 1: LiveAudioController start/stop race releases the microphone", () => {
  test("stop() while getUserMedia is pending stops the late stream and never opens AudioContext", async () => {
    const mediaRequested = deferred();
    const mediaDeferred = deferred();
    const { track, stream } = fakeStream();
    const { contexts, FakeAudioContext, FakeAudioWorkletNode } = makeAudioClasses();

    await withMockBrowserAudio(
      {
        getUserMedia: () => {
          mediaRequested.resolve(undefined);
          return mediaDeferred.promise;
        },
        AudioContext: FakeAudioContext,
        AudioWorkletNode: FakeAudioWorkletNode,
      },
      async () => {
        const controller = new LiveAudioController();
        const startPromise = controller.start({});

        await mediaRequested.promise;
        await controller.stop();
        mediaDeferred.resolve(stream);
        await startPromise;

        assert.equal(track.stopped, true, "mic track must be stopped when stop() beat getUserMedia");
        assert.equal(contexts.length, 0, "AudioContext must not be created after stop()");
        assert.equal(controller.isRunning(), false);
      },
    );
  });

  test("stop() while audioWorklet.addModule is pending stops tracks and closes AudioContext", async () => {
    const addModuleRequested = deferred();
    const addModuleDeferred = deferred();
    const { track, stream } = fakeStream();
    const { contexts, FakeAudioContext, FakeAudioWorkletNode } = makeAudioClasses({
      addModule: () => {
        addModuleRequested.resolve(undefined);
        return addModuleDeferred.promise;
      },
    });

    await withMockBrowserAudio(
      {
        getUserMedia: async () => stream,
        AudioContext: FakeAudioContext,
        AudioWorkletNode: FakeAudioWorkletNode,
      },
      async () => {
        const controller = new LiveAudioController();
        const startPromise = controller.start({});

        await addModuleRequested.promise;
        assert.equal(contexts.length, 1);

        await controller.stop();
        addModuleDeferred.resolve(undefined);
        await startPromise;

        assert.equal(track.stopped, true, "mic track must be stopped when stop() beat addModule");
        assert.equal(contexts[0].closed, true, "AudioContext must be closed when stop() beat addModule");
        assert.equal(controller.isRunning(), false);
      },
    );
  });

  test("concurrent double start() releases the superseded first stream", async () => {
    const firstMediaRequested = deferred();
    const firstMedia = deferred();
    const first = fakeStream();
    const second = fakeStream();
    let callCount = 0;
    const { contexts, FakeAudioContext, FakeAudioWorkletNode } = makeAudioClasses();

    await withMockBrowserAudio(
      {
        getUserMedia: () => {
          callCount += 1;
          if (callCount === 1) {
            firstMediaRequested.resolve(undefined);
            return firstMedia.promise;
          }
          return Promise.resolve(second.stream);
        },
        AudioContext: FakeAudioContext,
        AudioWorkletNode: FakeAudioWorkletNode,
      },
      async () => {
        const controller = new LiveAudioController();
        const start1 = controller.start({});
        await firstMediaRequested.promise;
        const start2 = controller.start({});

        await start2;
        firstMedia.resolve(first.stream);
        await start1;

        assert.equal(callCount, 2);
        assert.equal(first.track.stopped, true, "superseded start() must stop its mic track");
        assert.equal(second.track.stopped, false, "winning start() keeps its mic track active");
        assert.equal(contexts.length, 1);
        assert.equal(controller.isRunning(), true);

        await controller.stop();
        assert.equal(second.track.stopped, true);
        assert.equal(contexts[0].closed, true);
      },
    );
  });
});

describe("Finding 2: LiveAudioController closes AudioContext when worklet setup fails", () => {
  test("addModule rejection closes AudioContext and stops tracks", async () => {
    const { track, stream } = fakeStream();
    const { contexts, FakeAudioContext, FakeAudioWorkletNode } = makeAudioClasses({
      addModule: async () => {
        throw new Error("Failed to load pcm-worklet.js");
      },
    });

    await withMockBrowserAudio(
      {
        getUserMedia: async () => stream,
        AudioContext: FakeAudioContext,
        AudioWorkletNode: FakeAudioWorkletNode,
      },
      async () => {
        const controller = new LiveAudioController();
        await assert.rejects(() => controller.start({}), /Failed to load pcm-worklet\.js/);

        assert.equal(contexts.length, 1);
        assert.equal(contexts[0].closed, true, "AudioContext must be closed when addModule fails");
        assert.equal(track.stopped, true, "mic track must be stopped when addModule fails");
        assert.equal(controller.isRunning(), false);
      },
    );
  });

  test("AudioWorkletNode constructor failure disconnects source, closes AudioContext, and stops tracks", async () => {
    const { track, stream } = fakeStream();
    const { contexts, FakeAudioContext, FakeAudioWorkletNode } = makeAudioClasses({
      workletNodeThrows: new Error("Unknown processor"),
    });

    await withMockBrowserAudio(
      {
        getUserMedia: async () => stream,
        AudioContext: FakeAudioContext,
        AudioWorkletNode: FakeAudioWorkletNode,
      },
      async () => {
        const controller = new LiveAudioController();
        await assert.rejects(() => controller.start({}), /Unknown processor/);

        assert.equal(contexts.length, 1);
        assert.equal(contexts[0].sourceDisconnected, true);
        assert.equal(contexts[0].closed, true, "AudioContext must be closed when node creation fails");
        assert.equal(track.stopped, true);
        assert.equal(controller.isRunning(), false);
      },
    );
  });

  test("missing ctx.audioWorklet closes AudioContext and stops tracks", async () => {
    const { track, stream } = fakeStream();
    const { contexts, FakeAudioContext, FakeAudioWorkletNode } = makeAudioClasses({
      hasAudioWorklet: false,
    });

    await withMockBrowserAudio(
      {
        getUserMedia: async () => stream,
        AudioContext: FakeAudioContext,
        AudioWorkletNode: FakeAudioWorkletNode,
      },
      async () => {
        const controller = new LiveAudioController();
        await assert.rejects(() => controller.start({}), /AudioWorklet is not supported/);

        assert.equal(contexts.length, 1);
        assert.equal(contexts[0].closed, true);
        assert.equal(track.stopped, true);
      },
    );
  });
});

describe("Finding 3: exhausted-retry chunk resends with the same seq or notifies user of loss", () => {
  test("queues exhausted-retry chunk and resends it FIRST with the same seq when online returns", async () => {
    let networkDown = false;
    const delivered = [];
    const statuses = [];
    const attemptsBySeq = new Map();

    const queue = new AnswerAudioUploadQueue({
      uploadChunk: (seq, pcm, signal, callbacks) =>
        uploadAudioChunkWithRetry("sess-1", "ans-1", seq, pcm, {
          maxRetries: 2,
          baseDelayMs: 1,
          signal,
          onAttemptFailed: callbacks.onAttemptFailed,
          onRecovered: callbacks.onRecovered,
          uploadFn: async (_sid, aid, s, bytes) => {
            attemptsBySeq.set(s, (attemptsBySeq.get(s) ?? 0) + 1);
            if (networkDown) {
              throw new TypeError("Failed to fetch");
            }
            delivered.push({ seq: s, marker: bytes[0] });
            return {
              answer_id: aid,
              seq: s,
              text: `chunk ${s}`,
              stable_text: "",
              audio_s: (s + 1) * 0.6,
            };
          },
        }),
      isConflictError: isAudioChunkConflict,
      isRetryableError: isRetryableAudioError,
      onConnectionStatus: (status) => statuses.push(status),
    });

    // Chunk 0 succeeds normally.
    queue.enqueue(new Uint8Array([10]));
    await new Promise((r) => setTimeout(r, 15));
    assert.deepEqual(delivered, [{ seq: 0, marker: 10 }]);

    // Outage starts: chunk 1 exhausts all retries and stays queued at head with seq=1.
    networkDown = true;
    queue.enqueue(new Uint8Array([20]));
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(attemptsBySeq.get(1), 3, "initial attempt + 2 retries");
    assert.deepEqual(queue.getPendingSeqs(), [1], "failed chunk must stay at head of queue");
    assert.equal(statuses[statuses.length - 1], "offline");

    // Chunk 2 arrives while offline, queued behind chunk 1.
    queue.enqueue(new Uint8Array([30]));
    assert.deepEqual(queue.getPendingSeqs(), [1, 2]);

    // Connectivity returns: retryPending() resends chunk 1 FIRST with seq=1, then chunk 2.
    networkDown = false;
    await queue.retryPending();

    assert.deepEqual(delivered, [
      { seq: 0, marker: 10 },
      { seq: 1, marker: 20 },
      { seq: 2, marker: 30 },
    ]);
    assert.equal(statuses[statuses.length - 1], "online");

    const summary = await queue.drainBeforeFinalize();
    assert.deepEqual(summary, { deliveredCount: 3, lostSeqs: [], closedByConflict: false });
  });

  test("reports lostSeqs when a chunk remains undeliverable at finalize so the user is notified", async () => {
    const lostNotifications = [];
    const queue = new AnswerAudioUploadQueue({
      uploadChunk: (seq, pcm, signal, callbacks) =>
        uploadAudioChunkWithRetry("sess-1", "ans-1", seq, pcm, {
          maxRetries: 1,
          baseDelayMs: 1,
          signal,
          onAttemptFailed: callbacks.onAttemptFailed,
          onRecovered: callbacks.onRecovered,
          uploadFn: async (_sid, aid, s) => {
            if (s >= 1) throw new InterviewLiveApiError("Gateway timeout", 504);
            return { answer_id: aid, seq: s, text: "first part", stable_text: "", audio_s: 0.6 };
          },
        }),
      isConflictError: isAudioChunkConflict,
      isRetryableError: isRetryableAudioError,
      onChunksLost: (seqs) => lostNotifications.push(seqs),
    });

    queue.enqueue(new Uint8Array([1]));
    queue.enqueue(new Uint8Array([2]));

    const summary = await queue.drainBeforeFinalize();
    assert.equal(summary.deliveredCount, 1);
    assert.deepEqual(summary.lostSeqs, [1]);
    assert.equal(summary.closedByConflict, false);
    assert.deepEqual(lostNotifications, [[1]]);
  });

  test("409 invalid_state closes queue immediately without retrying or reporting offline", async () => {
    const statuses = [];
    let conflicts = 0;
    let calls = 0;

    const queue = new AnswerAudioUploadQueue({
      uploadChunk: (seq, pcm, signal, callbacks) =>
        uploadAudioChunkWithRetry("sess-1", "ans-1", seq, pcm, {
          maxRetries: 3,
          baseDelayMs: 1,
          signal,
          onAttemptFailed: callbacks.onAttemptFailed,
          onRecovered: callbacks.onRecovered,
          uploadFn: async () => {
            calls += 1;
            throw new InterviewLiveApiError("Answer already finalized.", 409, "invalid_state");
          },
        }),
      isConflictError: isAudioChunkConflict,
      isRetryableError: isRetryableAudioError,
      onConnectionStatus: (status) => statuses.push(status),
      onConflict: () => {
        conflicts += 1;
      },
    });

    queue.enqueue(new Uint8Array([1]));
    queue.enqueue(new Uint8Array([2]));
    const summary = await queue.drainBeforeFinalize();

    assert.equal(calls, 1, "must not retry 409 or send queued chunks after 409");
    assert.equal(conflicts, 1);
    assert.deepEqual(statuses, [], "must not mark connection retrying or offline on 409");
    assert.equal(summary.closedByConflict, true);
    assert.equal(queue.isClosed(), true);
    assert.equal(queue.enqueue(new Uint8Array([3])), null);
  });

  test("eviction with 34 backed-up chunks never drops in-flight head or shifts away the wrong chunk", async () => {
    const headUploadStarted = deferred();
    const headUploadGate = deferred();
    const deliveredSeqs = [];

    const queue = new AnswerAudioUploadQueue({
      uploadChunk: async (seq) => {
        if (seq === 0) {
          headUploadStarted.resolve(undefined);
          await headUploadGate.promise;
        }
        deliveredSeqs.push(seq);
        return {
          answer_id: "ans-1",
          seq,
          text: `chunk ${seq}`,
          stable_text: "",
          audio_s: (seq + 1) * 0.6,
        };
      },
      isConflictError: isAudioChunkConflict,
      isRetryableError: isRetryableAudioError,
    });

    // Enqueue head chunk 0 and wait until its upload is actively in flight.
    queue.enqueue(new Uint8Array([0]));
    await headUploadStarted.promise;

    // Back up 33 more chunks (seqs 1..33; 34 total > default 32-chunk cap) while seq 0 is in flight.
    for (let seq = 1; seq <= 33; seq += 1) {
      queue.enqueue(new Uint8Array([seq]));
    }

    // Seqs 1 and 2 (oldest queued non-in-flight chunks) were evicted; seq 0 stays at head.
    assert.deepEqual(queue.getPendingSeqs(), [0, ...Array.from({ length: 31 }, (_, i) => i + 3)]);

    // Now let the in-flight head upload succeed and drain the remaining queued chunks.
    headUploadGate.resolve(undefined);
    const summary = await queue.drainBeforeFinalize();

    const expectedDelivered = [0, ...Array.from({ length: 31 }, (_, i) => i + 3)];
    assert.deepEqual(deliveredSeqs, expectedDelivered);
    assert.equal(summary.deliveredCount, 32);
    assert.deepEqual(summary.lostSeqs, [1, 2]);
    assert.equal(summary.closedByConflict, false);
  });
});
