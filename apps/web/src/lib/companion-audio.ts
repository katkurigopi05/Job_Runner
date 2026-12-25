/** Captures the owner-selected interviewer feed. The consumer owns transport and retries. */
export type CompanionAudioState =
  | "idle"
  | "choosing"
  | "capturing"
  | "paused"
  | "unsupported"
  | "permission-denied"
  | "permission-revoked"
  | "wrong-source"
  | "no-audio"
  | "track-ended"
  | "overrun"
  | "failed";

export interface DisplaySource {
  surface: "browser" | "window";
  label: string;
}

export interface CompanionAudioOptions {
  /** Check the selected source against the owner's intended source before processing audio. */
  acceptsSource(source: DisplaySource): boolean;
  /** Resolving acknowledges delivery. A retry must use the same sequence number. */
  onChunk(chunk: { seq: number; pcm: Uint8Array }, signal: AbortSignal): void | Promise<void>;
  onState(state: CompanionAudioState): void;
  onLevel?(level: { rms: number; peak: number }): void;
  /** Supply only an authoritative status for this capture, when available. */
  permission?: PermissionStatus;
}

interface PendingChunk {
  seq: number;
  pcm: Uint8Array;
  rms: number;
  peak: number;
}

interface Capture {
  abort: AbortController;
  pending: PendingChunk[];
  paused: boolean;
  audio?: MediaStreamTrack;
  context?: AudioContext;
  source?: MediaStreamAudioSourceNode;
  worklet?: AudioWorkletNode;
  sink?: GainNode;
}

const CHUNK_SAMPLES = 8000;
const MAX_PENDING_CHUNKS = 4;

export class CompanionAudio {
  private capture?: Capture;
  private starting = false;

  private readonly options: CompanionAudioOptions;

  constructor(options: CompanionAudioOptions) {
    this.options = options;
  }

  async start(): Promise<void> {
    if (this.capture || this.starting) return;
    const media = globalThis.navigator?.mediaDevices;
    if (!media?.getDisplayMedia || typeof AudioContext === "undefined") {
      this.options.onState("unsupported");
      return;
    }

    this.starting = true;
    const capture: Capture = { abort: new AbortController(), pending: [], paused: false };
    this.capture = capture;
    const { signal } = capture.abort;
    const { permission } = this.options;
    try {
      this.options.onState("choosing");
      if (signal.aborted) return;
      const constraints: DisplayMediaStreamOptions & { systemAudio: "exclude" } = {
        audio: true,
        video: true,
        systemAudio: "exclude",
      };
      const stream = await media.getDisplayMedia(constraints);
      let audio: MediaStreamTrack;
      try {
        const video = stream.getVideoTracks()[0];
        const surface = video?.getSettings().displaySurface;
        const label = video?.label ?? "";
        for (const track of stream.getVideoTracks()) {
          track.stop();
          stream.removeTrack(track);
        }

        if (signal.aborted) return;
        if ((surface !== "browser" && surface !== "window") ||
            !this.options.acceptsSource({ surface, label })) {
          this.finish(capture, "wrong-source");
          return;
        }
        if (signal.aborted) return;
        const [selectedAudio] = stream.getAudioTracks();
        if (!selectedAudio) {
          this.finish(capture, "no-audio");
          return;
        }

        audio = capture.audio = selectedAudio;
      } finally {
        for (const track of stream.getTracks()) {
          if (track !== capture.audio) track.stop();
        }
      }

      const ended = () => this.finish(capture,
        permission?.state === "denied" ? "permission-revoked" : "track-ended");
      audio.addEventListener("ended", ended, { once: true, signal });
      permission?.addEventListener("change", () => {
        if (permission.state === "denied") this.finish(capture, "permission-revoked");
      }, { signal });
      if (permission?.state === "denied") {
        this.finish(capture, "permission-revoked");
        return;
      }
      if (audio.readyState === "ended") {
        ended();
        return;
      }

      const context = capture.context = new AudioContext();
      if (context.state === "suspended") await context.resume();
      if (signal.aborted) return;
      await context.audioWorklet.addModule("/interview-live/pcm-worklet.js");
      if (signal.aborted) return;

      const source = capture.source = context.createMediaStreamSource(new MediaStream([audio]));
      const worklet = capture.worklet = new AudioWorkletNode(context, "pcm-capture-processor", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        channelCount: 1,
        channelCountMode: "explicit",
        processorOptions: { chunkSamples: CHUNK_SAMPLES, maxPendingChunks: MAX_PENDING_CHUNKS },
      });
      const sink = capture.sink = context.createGain();
      sink.gain.value = 0;
      source.connect(worklet);
      worklet.connect(sink);
      sink.connect(context.destination);
      worklet.onprocessorerror = () => this.finish(capture, "failed");

      let seq = 0;
      let delivering = false;
      const deliver = async () => {
        delivering = true;
        try {
          let chunk = capture.pending.shift();
          while (!signal.aborted && chunk) {
            const { rms, peak, seq, pcm } = chunk;
            this.options.onLevel?.({ rms, peak });
            if (signal.aborted) return;
            await this.options.onChunk({ seq, pcm }, signal);
            if (!signal.aborted) worklet.port.postMessage({ type: "ack_chunk" });
            chunk = capture.pending.shift();
          }
        } catch {
          this.finish(capture, "failed");
        } finally {
          delivering = false;
        }
      };
      worklet.port.onmessage = ({ data }) => {
        if (signal.aborted) return;
        if (data?.type === "overrun") {
          this.finish(capture, "overrun");
          return;
        }
        if (data?.type !== "chunk" || !(data.pcm instanceof ArrayBuffer) ||
            data.pcm.byteLength !== CHUNK_SAMPLES * 2) return;
        if (capture.paused) {
          worklet.port.postMessage({ type: "ack_chunk" });
          return;
        }

        capture.pending.push({ seq, pcm: new Uint8Array(data.pcm), rms: data.rms, peak: data.peak });
        seq += 1;
        if (!delivering) void deliver();
      };
      worklet.port.postMessage({ type: "set_mode", mode: "listening" });
      this.options.onState("capturing");
    } catch (error) {
      const denied = error instanceof DOMException && error.name === "NotAllowedError";
      this.finish(capture, denied ? "permission-denied" : "failed");
    } finally {
      this.starting = false;
    }
  }

  /** Hear nothing and drop what is queued. The track stays, so resuming asks nothing. */
  pause(): void {
    const { capture } = this;
    if (!capture?.audio || !capture.worklet || capture.paused) return;
    const { port } = capture.worklet;
    capture.paused = true;
    capture.audio.enabled = false;
    port.postMessage({ type: "set_mode", mode: "idle" });
    capture.pending.splice(0).forEach(() => port.postMessage({ type: "ack_chunk" }));
    this.options.onState("paused");
  }

  resume(): void {
    const { capture } = this;
    if (!capture?.audio || !capture.worklet || !capture.paused) return;
    capture.paused = false;
    capture.audio.enabled = true;
    capture.worklet.port.postMessage({ type: "set_mode", mode: "listening" });
    this.options.onState("capturing");
  }

  stop(): void {
    if (this.capture) this.finish(this.capture, "idle");
  }

  private finish(capture: Capture, state: CompanionAudioState): void {
    if (this.capture !== capture) return;
    this.capture = undefined;
    capture.pending.length = 0;
    capture.abort.abort();
    capture.audio?.stop();
    if (capture.worklet) {
      capture.worklet.onprocessorerror = null;
      capture.worklet.port.onmessage = null;
      capture.worklet.port.close();
      capture.worklet.disconnect();
    }
    capture.source?.disconnect();
    capture.sink?.disconnect();
    void capture.context?.close().catch(() => undefined);
    this.options.onState(state);
  }
}
