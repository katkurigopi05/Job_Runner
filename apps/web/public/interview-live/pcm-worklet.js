/* global AudioWorkletProcessor, currentTime, registerProcessor, sampleRate */

/**
 * AudioWorklet processor for local mock interview capture.
 *
 * - Downsamples mono input to 16 kHz signed 16-bit little-endian PCM (s16le).
 * - Posts ~0.6 s chunks (9,600 samples = 19,200 bytes) while capturing.
 * - Calibrates ambient noise floor during the first 0.5 s of listening.
 * - Ends an answer after ~1.2 s of silence following speech in auto-VAD mode.
 * - Monitors for barge-in during SPEAKING without buffering/sending audio (half duplex).
 * - With `frames`, says for every frame whether there was speech and when, and leaves the
 *   end of the answer to the page. The last moment before a barge-in is then kept.
 */

const TARGET_SAMPLE_RATE = 16000;
const CHUNK_SAMPLES = 9600; // 0.6 s at 16 kHz (within 0.5-1.0 s target)
const FRAME_MS = 50;
const CALIBRATION_MS = 500;
const SPEECH_MIN_MS = 150;
const SILENCE_END_MS = 1200;
const BARGE_IN_MIN_MS = 250;
const LOUD_FRAMES_FOR_SPEECH = 2; // One loud frame is a click, not a word.
const KEPT_BEFORE_BARGE_IN = 6400; // 0.4 s at 16 kHz: the words that made the barge-in.

class PcmCaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.chunkSamples =
      typeof opts.chunkSamples === "number" && opts.chunkSamples >= 4000
        ? Math.floor(opts.chunkSamples)
        : CHUNK_SAMPLES;
    this.silenceEndMs =
      typeof opts.silenceEndMs === "number" && opts.silenceEndMs >= 400
        ? opts.silenceEndMs
        : SILENCE_END_MS;

    this.frames = opts.frames === true;
    this.loudFrames = 0;

    // Mode: "idle" | "barge_in" | "listening" | "ptt_idle" | "ptt_recording"
    this.mode = "idle";

    // Resampler state (linear interpolation from input `sampleRate` -> 16 kHz)
    this.step = sampleRate / TARGET_SAMPLE_RATE;
    this.resampleOffset = 0;
    this.hasPrev = false;
    this.prevSample = 0;

    // Outgoing 16 kHz s16le buffer
    this.pcmBuffer = new Int16Array(this.chunkSamples);
    this.pcmCount = 0;
    this.keptSamples = Math.min(KEPT_BEFORE_BARGE_IN, this.chunkSamples >> 1);
    this.maxPendingChunks = opts.maxPendingChunks ?? 0;
    this.pendingChunks = 0;
    this.rms = 0;
    this.peak = 0;

    // Energy / VAD analysis frame (~50 ms at input sampleRate)
    this.frameTarget = Math.max(128, Math.round((sampleRate * FRAME_MS) / 1000));
    this.energySqSum = 0;
    this.framePeak = 0;
    this.frameCount = 0;

    // Adaptive noise floor & VAD state
    this.noiseFloor = 0.008;
    this.calibrationSamples = [];
    this.calibrating = false;
    this.speechMs = 0;
    this.speechHeard = false;
    this.silenceMs = 0;
    this.bargeInMs = 0;
    this.bargeInFired = false;

    this.port.onmessage = (event) => {
      const msg = event.data;
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "set_mode") {
        this._setMode(msg.mode);
      } else if (msg.type === "ack_chunk" && this.pendingChunks > 0) {
        this.pendingChunks -= 1;
      } else if (msg.type === "flush") {
        this._flushChunk();
        this.port.postMessage({ type: "flushed" });
      } else if (msg.type === "reset_vad") {
        this._resetVad(true);
      }
    };
  }

  _setMode(nextMode) {
    const valid =
      nextMode === "idle" ||
      nextMode === "barge_in" ||
      nextMode === "listening" ||
      nextMode === "ptt_idle" ||
      nextMode === "ptt_recording";
    if (!valid) return;

    const wasCapturing = this.mode === "listening" || this.mode === "ptt_recording";
    const willCapture = nextMode === "listening" || nextMode === "ptt_recording";
    if (wasCapturing && !willCapture) {
      this.pcmCount = 0;
    }

    const isCutIn = this.frames && this.bargeInFired && nextMode === "listening";
    this.mode = nextMode;
    this.loudFrames = 0;
    this.bargeInMs = 0;
    this.bargeInFired = false;

    if (isCutIn) {
      // Already talking: keep those words, and do not measure the room from them.
      this._resetVad(false);
    } else if (nextMode === "listening") {
      this.pcmCount = 0;
      this.resampleOffset = 0;
      this._resetVad(true);
    } else if (nextMode === "ptt_recording") {
      this.pcmCount = 0;
      this.resampleOffset = 0;
      this._resetVad(false);
    } else if (nextMode === "idle" || nextMode === "ptt_idle" || nextMode === "barge_in") {
      this.pcmCount = 0;
      this.speechMs = 0;
      this.speechHeard = false;
      this.silenceMs = 0;
      this.calibrating = false;
    }
  }

  _resetVad(calibrate) {
    this.calibrationSamples = [];
    this.calibrating = calibrate;
    this.speechMs = 0;
    this.speechHeard = false;
    this.silenceMs = 0;
  }

  _speechThreshold() {
    return Math.max(0.015, this.noiseFloor * 2.8 + 0.008);
  }

  _bargeInThreshold() {
    return Math.max(0.032, this.noiseFloor * 3.5 + 0.016);
  }

  _flushChunk() {
    if (this.pcmCount <= 0) return;
    if (this.maxPendingChunks && this.pendingChunks >= this.maxPendingChunks) {
      this._setMode("idle");
      this.port.postMessage({ type: "overrun" });
      return;
    }
    const slice = this.pcmBuffer.slice(0, this.pcmCount);
    this.pcmCount = 0;
    const chunk = { type: "chunk", pcm: slice.buffer };
    if (this.maxPendingChunks) {
      this.pendingChunks += 1;
      chunk.rms = this.rms;
      chunk.peak = this.peak;
    }
    this.port.postMessage(chunk, [slice.buffer]);
  }

  _appendPcmSample(floatVal) {
    const clamped = floatVal > 1 ? 1 : floatVal < -1 ? -1 : floatVal;
    const intVal = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
    if (this.maxPendingChunks && this.mode === "idle") return;
    this.pcmBuffer[this.pcmCount] = intVal;
    this.pcmCount += 1;
    if (this.mode === "barge_in") {
      if (this.pcmCount >= this.pcmBuffer.length) {
        this.pcmBuffer.copyWithin(0, this.pcmCount - this.keptSamples, this.pcmCount);
        this.pcmCount = this.keptSamples;
      }
      return;
    }
    if (this.pcmCount >= this.chunkSamples) {
      this._flushChunk();
    }
  }

  _resampleBlock(input) {
    const len = input.length;
    if (len === 0) return;

    // Fast path when input is already 16 kHz
    if (Math.abs(this.step - 1) < 1e-6) {
      for (let i = 0; i < len; i += 1) {
        this._appendPcmSample(input[i]);
      }
      this.prevSample = input[len - 1];
      this.hasPrev = true;
      return;
    }

    let pos = this.resampleOffset;
    const step = this.step;
    while (pos < len) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      let s0;
      let s1;
      if (idx < 0) {
        s0 = this.hasPrev ? this.prevSample : input[0];
        s1 = input[0];
      } else {
        s0 = input[idx];
        s1 = idx + 1 < len ? input[idx + 1] : input[len - 1];
      }
      this._appendPcmSample(s0 + (s1 - s0) * frac);
      pos += step;
    }
    this.resampleOffset = pos - len;
    this.prevSample = input[len - 1];
    this.hasPrev = true;
  }

  _evaluateFrame(rms, peak) {
    if (this.maxPendingChunks) {
      this.rms = rms;
      this.peak = peak;
      return;
    }
    const frameDurationMs = (this.frameCount / sampleRate) * 1000;
    const threshold = this._speechThreshold();
    let speaking = rms >= threshold;

    if (this.mode === "listening") {
      if (this.calibrating) {
        this.calibrationSamples.push(rms);
        const calMs = this.calibrationSamples.length * FRAME_MS;
        if (calMs >= CALIBRATION_MS) {
          const sorted = this.calibrationSamples.slice().sort((a, b) => a - b);
          // Use the lower quartile so immediate speech doesn't inflate the noise floor.
          const q25 = sorted[Math.floor(sorted.length * 0.25)] || 0.008;
          this.noiseFloor = Math.min(0.04, Math.max(0.003, q25));
          this.calibrating = false;
        }
      }

      const activeThreshold = this._speechThreshold();
      speaking = rms >= activeThreshold;
      if (speaking) {
        this.speechMs += frameDurationMs;
        this.silenceMs = 0;
        if (this.speechMs >= SPEECH_MIN_MS) {
          this.speechHeard = true;
        }
      } else {
        if (!this.speechHeard) {
          this.speechMs = Math.max(0, this.speechMs - frameDurationMs);
        } else if (rms < activeThreshold * 0.8) {
          this.silenceMs += frameDurationMs;
          if (!this.frames && this.silenceMs >= this.silenceEndMs) {
            this._flushChunk();
            this.mode = "idle";
            this.speechHeard = false;
            this.silenceMs = 0;
            this.speechMs = 0;
            this.port.postMessage({ type: "end_of_speech" });
          }
        }
      }
    } else if (this.mode === "barge_in") {
      const bargeThreshold = this._bargeInThreshold();
      speaking = rms >= bargeThreshold;
      if (speaking && !this.bargeInFired) {
        this.bargeInMs += frameDurationMs;
        if (this.bargeInMs >= BARGE_IN_MIN_MS) {
          this.bargeInFired = true;
          this.port.postMessage({ type: "barge_in" });
        }
      } else {
        this.bargeInMs = Math.max(0, this.bargeInMs - frameDurationMs);
      }
    }

    this.port.postMessage({
      type: "level",
      rms,
      peak,
      speaking,
      calibrating: this.calibrating,
      speechHeard: this.speechHeard,
    });
    if (this.frames) this._postFrame(speaking);
  }

  /** `time` is when the frame began, on the AudioContext's clock: a quiet one dates the last sound. */
  _postFrame(isLoud) {
    if (this.mode !== "listening" && this.mode !== "barge_in") return;
    this.loudFrames = isLoud ? this.loudFrames + 1 : 0;
    const speaking =
      this.mode === "barge_in" ? this.bargeInFired : this.loudFrames >= LOUD_FRAMES_FOR_SPEECH;
    if (isLoud && !speaking) return;
    const time = currentTime - (this.frameCount - this.blockLength) / sampleRate;
    this.port.postMessage({ type: "frame", speaking, time });
  }

  process(inputs) {
    const input = inputs[0] && inputs[0][0];
    if (!input || input.length === 0) {
      return true;
    }

    this.blockLength = input.length;

    // Half duplex: only resample and buffer PCM chunks during LISTENING or PTT recording.
    // With `frames`, the last moment of BARGE_IN is held too, and sent only if it was one.
    const isHeld = this.frames && this.mode === "barge_in";
    if (this.mode === "listening" || this.mode === "ptt_recording" || isHeld) {
      this._resampleBlock(input);
    }

    for (let i = 0; i < input.length; i += 1) {
      const s = input[i];
      const abs = s < 0 ? -s : s;
      if (abs > this.framePeak) this.framePeak = abs;
      this.energySqSum += s * s;
      this.frameCount += 1;
    }

    if (this.frameCount >= this.frameTarget) {
      const rms = Math.sqrt(this.energySqSum / this.frameCount);
      const peak = this.framePeak;
      this._evaluateFrame(rms, peak);
      this.energySqSum = 0;
      this.framePeak = 0;
      this.frameCount = 0;
    }

    return true;
  }
}

registerProcessor("pcm-capture-processor", PcmCaptureProcessor);
