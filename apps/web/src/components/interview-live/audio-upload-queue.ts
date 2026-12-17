/**
 * Bounded per-answer FIFO audio chunk uploader with head-of-line resend.
 *
 * - Keeps a failed chunk at the head of the queue after retries are exhausted so
 *   the next connectivity recovery resends it first with the exact same `seq`.
 * - Treats 409 conflict as final: stops sending chunks without retrying or
 *   reporting the connection offline.
 * - Reports any chunks still undelivered before finalize so the UI can warn the
 *   owner rather than leaving a silent gap in the transcript.
 *
 * Kept free of runtime imports so Node's native test runner executes it directly.
 */

import type { LiveDelivery } from "@/lib/interview-live-insights";

export interface QueuedPartial {
  answer_id: string;
  seq: number;
  text: string;
  stable_text: string;
  audio_s: number;
  live?: LiveDelivery | null;
}

export interface UploadChunkCallbacks {
  onAttemptFailed: (attempt: number, error: unknown, exhausted: boolean) => void;
  onRecovered: () => void;
}

export interface AudioUploadQueueOptions {
  maxPendingChunks?: number;
  uploadChunk: (
    seq: number,
    pcm: Uint8Array,
    signal: AbortSignal,
    callbacks: UploadChunkCallbacks,
  ) => Promise<QueuedPartial>;
  isConflictError: (error: unknown) => boolean;
  isRetryableError: (error: unknown) => boolean;
  onPartial?: (partial: QueuedPartial) => void;
  onConnectionStatus?: (status: "online" | "retrying" | "offline") => void;
  onConflict?: () => void;
  onChunksLost?: (lostSeqs: number[]) => void;
}

export interface DrainSummary {
  deliveredCount: number;
  lostSeqs: number[];
  closedByConflict: boolean;
}

interface PendingChunk {
  seq: number;
  pcm: Uint8Array;
}

const DEFAULT_MAX_PENDING_CHUNKS = 32;

export class AnswerAudioUploadQueue {
  private readonly maxPendingChunks: number;
  private readonly options: AudioUploadQueueOptions;
  private nextSeq = 0;
  private pending: PendingChunk[] = [];
  private droppedSeqs: number[] = [];
  private deliveredCount = 0;
  private inFlight: PendingChunk | null = null;
  private draining: Promise<void> | null = null;
  private closed = false;
  private aborted = false;
  private hadOfflineFailure = false;
  private controller = new AbortController();

  constructor(options: AudioUploadQueueOptions) {
    this.options = options;
    this.maxPendingChunks = options.maxPendingChunks ?? DEFAULT_MAX_PENDING_CHUNKS;
  }

  enqueue(pcm: Uint8Array): number | null {
    if (this.closed || this.aborted) return null;
    const seq = this.nextSeq;
    this.nextSeq += 1;
    if (this.pending.length >= this.maxPendingChunks) {
      // Never evict pending[0] while it is actively uploading in flight.
      const evictIndex = this.inFlight !== null && this.pending[0] === this.inFlight ? 1 : 0;
      if (evictIndex < this.pending.length) {
        const [evicted] = this.pending.splice(evictIndex, 1);
        if (evicted) {
          this.droppedSeqs.push(evicted.seq);
          this.options.onChunksLost?.(this.getLostSeqs());
        }
      } else {
        this.droppedSeqs.push(seq);
        this.options.onChunksLost?.(this.getLostSeqs());
        return seq;
      }
    }
    this.pending.push({ seq, pcm });
    void this.kickDrain();
    return seq;
  }

  async retryPending(): Promise<void> {
    if (this.draining) {
      await this.draining;
    }
    if (this.closed || this.aborted || this.pending.length === 0) {
      return;
    }
    await this.kickDrain();
  }

  async drainBeforeFinalize(): Promise<DrainSummary> {
    if (this.draining) {
      await this.draining;
    }
    if (!this.closed && !this.aborted && this.pending.length > 0) {
      await this.kickDrain();
    }
    const lostSeqs = this.getLostSeqs();
    if (lostSeqs.length > 0 && !this.closed && !this.aborted) {
      this.options.onChunksLost?.(lostSeqs);
    }
    return {
      deliveredCount: this.deliveredCount,
      lostSeqs,
      closedByConflict: this.closed,
    };
  }

  abort(): void {
    this.aborted = true;
    this.inFlight = null;
    this.pending.length = 0;
    this.controller.abort();
  }

  isClosed(): boolean {
    return this.closed;
  }

  getDeliveredCount(): number {
    return this.deliveredCount;
  }

  getPendingSeqs(): number[] {
    return this.pending.map((item) => item.seq);
  }

  getLostSeqs(): number[] {
    return [...this.droppedSeqs, ...this.pending.map((item) => item.seq)];
  }

  private kickDrain(): Promise<void> {
    if (this.draining) return this.draining;
    const run = this.drainLoop().finally(() => {
      if (this.draining === run) {
        this.draining = null;
      }
    });
    this.draining = run;
    return run;
  }

  private removePending(target: PendingChunk): boolean {
    const index = this.pending.indexOf(target);
    if (index === -1) return false;
    this.pending.splice(index, 1);
    return true;
  }

  private async drainLoop(): Promise<void> {
    while (!this.closed && !this.aborted && this.pending.length > 0) {
      const head = this.pending[0];
      this.inFlight = head;
      try {
        const partial = await this.options.uploadChunk(head.seq, head.pcm, this.controller.signal, {
          onAttemptFailed: (_attempt, _err, exhausted) => {
            if (this.closed || this.aborted || this.controller.signal.aborted) return;
            this.options.onConnectionStatus?.(exhausted ? "offline" : "retrying");
          },
          onRecovered: () => {
            if (this.closed || this.aborted || this.controller.signal.aborted) return;
            this.hadOfflineFailure = false;
            this.options.onConnectionStatus?.("online");
          },
        });
        if (this.closed || this.aborted || this.controller.signal.aborted) return;
        this.removePending(head);
        this.deliveredCount += 1;
        if (this.hadOfflineFailure) {
          this.hadOfflineFailure = false;
          this.options.onConnectionStatus?.("online");
        }
        this.options.onPartial?.(partial);
      } catch (err) {
        if (
          this.aborted ||
          this.controller.signal.aborted ||
          ((err instanceof DOMException || err instanceof Error) && err.name === "AbortError")
        ) {
          return;
        }
        if (this.options.isConflictError(err)) {
          this.closed = true;
          this.pending.length = 0;
          this.controller.abort();
          this.options.onConflict?.();
          return;
        }
        if (!this.options.isRetryableError(err)) {
          this.removePending(head);
          this.droppedSeqs.push(head.seq);
          this.options.onChunksLost?.(this.getLostSeqs());
          continue;
        }
        // Keep the failed chunk at the head of the queue so the next send attempt
        // retries it first with the exact same `seq` once connectivity returns.
        this.hadOfflineFailure = true;
        this.options.onConnectionStatus?.("offline");
        break;
      } finally {
        if (this.inFlight === head) {
          this.inFlight = null;
        }
      }
    }
  }
}
