/** Sends one answer's sound in order, and hands back the words heard so far. */

type Pcm = Uint8Array<ArrayBuffer>;

export interface HearingPorts {
  newId: () => string;
  send: (answerId: string, seq: number, pcm: Pcm) => Promise<{ text: string }>;
  /** The answer once all the sound sent so far is written down, or what there is after `ms`. */
  words?: (answerId: string, ms: number) => Promise<{ text: string }>;
  onText: (answerId: string, text: string) => void;
  onError: (error: unknown) => void;
}

export class AnswerHearing {
  private readonly ports: HearingPorts;
  private seq = 0;
  /** The chunk before the first word: it may hold the start of it. */
  private before: Pcm | null = null;
  private tail: Promise<void> = Promise.resolve();
  answerId: string;

  constructor(ports: HearingPorts) {
    this.ports = ports;
    this.answerId = ports.newId();
  }

  /** The next sound belongs to another answer. */
  startAnswer(): void {
    this.answerId = this.ports.newId();
    this.seq = 0;
    this.before = null;
  }

  /** A quiet room is not sent anywhere. */
  add(pcm: Pcm, isTalking: boolean): void {
    if (!isTalking) {
      this.before = pcm;
      return;
    }
    if (this.before) this.queue(this.before);
    this.before = null;
    this.queue(pcm);
  }

  /** Resolves once every chunk sent so far has its transcript, or after `ms`. */
  async settled(ms: number): Promise<void> {
    const { answerId } = this;
    const started = Date.now();
    const finished = this.tail.then(async () => {
      const left = Math.max(0, ms - (Date.now() - started));
      if (!this.ports.words || this.seq === 0) return;
      try {
        const { text } = await this.ports.words(answerId, left);
        this.ports.onText(answerId, text);
      } catch (error) {
        this.ports.onError(error);
      }
    });
    let timer: ReturnType<typeof setTimeout> | undefined;
    const limit = new Promise<void>((resolve) => { timer = setTimeout(resolve, ms); });
    await Promise.race([finished, limit]);
    clearTimeout(timer);
  }

  private queue(pcm: Pcm): void {
    const { answerId, seq } = this;
    this.seq += 1;
    this.tail = this.tail.then(async () => {
      try {
        const { text } = await this.ports.send(answerId, seq, pcm);
        this.ports.onText(answerId, text);
      } catch (error) {
        this.ports.onError(error);
      }
    });
  }
}
