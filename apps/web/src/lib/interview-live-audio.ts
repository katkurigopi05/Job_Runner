/**
 * Browser audio capture (AudioWorklet -> 16 kHz s16le PCM) and optional
 * local-only camera preview for the live mock interview.
 *
 * Privacy:
 * - Audio stays in memory and is only sent to `/api/interview/live/...` on loopback.
 * - Camera preview stays inside the local `<video>` element: never uploaded, never stored,
 *   never analysed in Wave 1.
 */

export type WorkletMode = "idle" | "barge_in" | "listening" | "ptt_idle" | "ptt_recording";

export interface AudioDeviceOption {
  deviceId: string;
  label: string;
}

export interface AudioLevelSample {
  rms: number;
  peak: number;
  speaking: boolean;
  calibrating: boolean;
  speechHeard: boolean;
}

export interface AudioFrame {
  speaking: boolean;
  /** When the frame began, on `performance.now()`'s clock. */
  at: number;
}

export interface AudioControllerOptions {
  deviceId?: string;
  chunkSamples?: number;
  silenceEndMs?: number;
  onChunk?: (pcm: Uint8Array) => void;
  onLevel?: (sample: AudioLevelSample) => void;
  onEndOfSpeech?: () => void;
  onBargeIn?: () => void;
  /** Asks for a message on every frame. The answer then never ends by itself. */
  onFrame?: (frame: AudioFrame) => void;
}

const WORKLET_URL = "/interview-live/pcm-worklet.js";

export function isPermissionDeniedError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const name = "name" in error ? String((error as { name?: unknown }).name ?? "") : "";
  const message = "message" in error ? String((error as { message?: unknown }).message ?? "") : "";
  return (
    name === "NotAllowedError" ||
    name === "PermissionDeniedError" ||
    name === "SecurityError" ||
    /permission denied|notallowederror|denied/i.test(message)
  );
}

export async function listAudioInputDevices(): Promise<AudioDeviceOption[]> {
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.enumerateDevices) {
    return [];
  }
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const mics = devices.filter((d) => d.kind === "audioinput");
    return mics.map((device, index) => ({
      deviceId: device.deviceId,
      label: device.label.trim() || `Microphone ${index + 1}`,
    }));
  } catch {
    return [];
  }
}

export class LiveAudioController {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private worklet: AudioWorkletNode | null = null;
  private sink: GainNode | null = null;
  private mode: WorkletMode = "idle";
  private flushResolvers: (() => void)[] = [];
  private activeDeviceId: string | undefined;
  private generation = 0;

  isRunning(): boolean {
    return this.stream !== null && this.worklet !== null;
  }

  getDeviceId(): string | undefined {
    return this.activeDeviceId;
  }

  private async releaseResources(
    stream: MediaStream | null,
    context: AudioContext | null,
    source: MediaStreamAudioSourceNode | null,
    worklet: AudioWorkletNode | null,
    sink: GainNode | null,
  ): Promise<void> {
    try {
      worklet?.port.postMessage({ type: "set_mode", mode: "idle" });
      if (worklet) worklet.port.onmessage = null;
      source?.disconnect();
      worklet?.disconnect();
      sink?.disconnect();
    } catch {
      // Ignore disconnect errors during teardown.
    }

    if (context) {
      await context.close().catch(() => undefined);
    }
    if (stream) {
      stream.getTracks().forEach((track) => track.stop());
    }
  }

  private async teardownActive(): Promise<void> {
    const resolvers = this.flushResolvers.splice(0);
    for (const resolve of resolvers) resolve();

    const stream = this.stream;
    const context = this.context;
    const source = this.source;
    const worklet = this.worklet;
    const sink = this.sink;

    this.stream = null;
    this.context = null;
    this.source = null;
    this.worklet = null;
    this.sink = null;
    this.mode = "idle";
    this.activeDeviceId = undefined;

    await this.releaseResources(stream, context, source, worklet, sink);
  }

  async start(options: AudioControllerOptions): Promise<void> {
    const myGen = ++this.generation;
    await this.teardownActive();
    if (this.generation !== myGen) return;

    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      throw new Error("Microphone capture is not available in this browser.");
    }
    if (typeof AudioContext === "undefined") {
      throw new Error("Web Audio API is not available in this browser.");
    }

    const audioConstraints: MediaTrackConstraints = {
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
      channelCount: 1,
    };
    if (options.deviceId) {
      audioConstraints.deviceId = { ideal: options.deviceId };
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: audioConstraints,
      video: false,
    });
    if (this.generation !== myGen) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }

    let ctx: AudioContext | null = null;
    let source: MediaStreamAudioSourceNode | null = null;
    let worklet: AudioWorkletNode | null = null;
    let sink: GainNode | null = null;

    try {
      ctx = new AudioContext();
      if (ctx.state === "suspended") {
        await ctx.resume().catch(() => undefined);
      }
      if (this.generation !== myGen) {
        await this.releaseResources(stream, ctx, null, null, null);
        return;
      }
      if (!ctx.audioWorklet) {
        throw new Error("AudioWorklet is not supported in this browser.");
      }

      await ctx.audioWorklet.addModule(WORKLET_URL);
      if (this.generation !== myGen) {
        await this.releaseResources(stream, ctx, null, null, null);
        return;
      }

      source = ctx.createMediaStreamSource(stream);
      worklet = new AudioWorkletNode(ctx, "pcm-capture-processor", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        channelCount: 1,
        processorOptions: {
          chunkSamples: options.chunkSamples,
          silenceEndMs: options.silenceEndMs,
          frames: options.onFrame !== undefined,
        },
      });
      // Connect through a zero-gain sink so Chromium consistently schedules the worklet.
      sink = ctx.createGain();
      sink.gain.value = 0;

      const audioClock = ctx;
      worklet.port.onmessage = (event: MessageEvent) => {
        if (this.generation !== myGen) return;
        const msg = event.data;
        if (!msg || typeof msg !== "object") return;
        if (msg.type === "chunk" && msg.pcm instanceof ArrayBuffer) {
          options.onChunk?.(new Uint8Array(msg.pcm));
        } else if (msg.type === "level") {
          options.onLevel?.({
            rms: Number(msg.rms ?? 0),
            peak: Number(msg.peak ?? 0),
            speaking: Boolean(msg.speaking),
            calibrating: Boolean(msg.calibrating),
            speechHeard: Boolean(msg.speechHeard),
          });
        } else if (msg.type === "frame") {
          const ageMs = Math.max(0, (audioClock.currentTime - Number(msg.time)) * 1000);
          options.onFrame?.({ speaking: Boolean(msg.speaking), at: performance.now() - ageMs });
        } else if (msg.type === "end_of_speech") {
          options.onEndOfSpeech?.();
        } else if (msg.type === "barge_in") {
          options.onBargeIn?.();
        } else if (msg.type === "flushed") {
          const resolvers = this.flushResolvers.splice(0);
          for (const resolve of resolvers) resolve();
        }
      };

      source.connect(worklet);
      worklet.connect(sink);
      sink.connect(ctx.destination);

      if (this.generation !== myGen) {
        await this.releaseResources(stream, ctx, source, worklet, sink);
        return;
      }

      this.stream = stream;
      this.context = ctx;
      this.source = source;
      this.worklet = worklet;
      this.sink = sink;
      this.activeDeviceId = options.deviceId;
      this.mode = "idle";
    } catch (err) {
      await this.releaseResources(stream, ctx, source, worklet, sink);
      throw err;
    }
  }

  setMode(mode: WorkletMode): void {
    this.mode = mode;
    if (this.context && this.context.state === "suspended" && mode !== "idle") {
      void this.context.resume().catch(() => undefined);
    }
    this.worklet?.port.postMessage({ type: "set_mode", mode });
  }

  getMode(): WorkletMode {
    return this.mode;
  }

  flush(timeoutMs = 300): Promise<void> {
    if (!this.worklet) return Promise.resolve();
    return new Promise((resolve) => {
      let settled = false;
      const done = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve();
      };
      const timer = setTimeout(done, timeoutMs);
      this.flushResolvers.push(done);
      this.worklet?.port.postMessage({ type: "flush" });
    });
  }

  async stop(): Promise<void> {
    this.generation += 1;
    await this.teardownActive();
  }
}

export async function startLocalCameraPreview(
  videoEl: HTMLVideoElement | null,
): Promise<MediaStream> {
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
    throw new Error("Camera preview is not available in this browser.");
  }
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: false,
    video: { width: { ideal: 640 }, height: { ideal: 360 }, facingMode: "user" },
  });
  if (videoEl) {
    videoEl.srcObject = stream;
    await videoEl.play().catch(() => undefined);
  }
  return stream;
}

export function stopMediaStream(
  stream: MediaStream | null,
  videoEl?: HTMLVideoElement | null,
): void {
  if (stream) {
    stream.getTracks().forEach((track) => track.stop());
  }
  if (videoEl) {
    videoEl.srcObject = null;
  }
}
