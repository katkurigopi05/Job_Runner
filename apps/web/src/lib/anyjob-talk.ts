/**
 * One practice interview for one job: joins the turn machine to the server, the
 * microphone and the voice. A job change closes this object and makes another, so
 * nothing that arrives late for the old job has anywhere to go.
 */

import type { AnyJobApi, InterviewerTurn, ReplyAsk, ReplyLine, ResumeSession, SessionView, Step } from "./anyjob-api.ts";
import type { ExamFault } from "./anyjob-exam.ts";
import { resumePractice } from "./anyjob-resume.ts";
import { AnswerHearing } from "./anyjob-hearing.ts";
import { ENGLISH_TURN_WORDS } from "./anyjob-turn-words.ts";
import { CONFIRM_SHORT_MS, initialTurn, openingTurn, stepTurn, wordsOf } from "./anyjob-turn.ts";
import type { TurnAction, TurnEvent, TurnState } from "./anyjob-turn.ts";
import type { Voice, VoiceEvents } from "./anyjob-voice.ts";
import type { AudioControllerOptions, WorkletMode } from "./interview-live-audio.ts";

/** The longest a reply waits for the newest transcript. */
export const TRANSCRIPT_WAIT_MS = 700;
/** Sound is sent this long after the last word, in case the pause is only a pause. */
const TRAILING_MS = 2_000;
const NO_TURN_WORDS = { connecting: [], fillers: [] };

export interface TalkAudio {
  start: (options: AudioControllerOptions) => Promise<void>;
  setMode: (mode: WorkletMode) => void;
  getMode: () => WorkletMode;
  flush: (timeoutMs?: number) => Promise<void>;
  stop: () => Promise<void>;
}

export interface TalkPorts {
  api: AnyJobApi;
  createVoice: (language: string, events: VoiceEvents) => Voice;
  createAudio: () => TalkAudio;
  newId: () => string;
  now: () => number;
  onExamFault?: (kind: ExamFault, ask?: ReplyAsk) => void;
  /** False when this computer cannot speak the language: silence is then no fault. */
  hasVoice?: (language: string) => boolean;
}

export interface Exchange {
  revision: number;
  answer: string;
  reply: string;
  because: string;
  /** What a lesson asks for now, and for which skill. Null in an interview. */
  step: Step | null;
  skillId: string | null;
  /** From the last sound (or Send) to the first speech (or first words shown). */
  responseMs: number | null;
  isAudible: boolean;
  isTyped: boolean;
  isCut: boolean;
}

export interface TalkView {
  session: SessionView;
  status: "listening" | "thinking" | "speaking" | "finished";
  heard: string;
  /** False until the interviewer has begun; then a reply can be talked over. */
  canAnswer: boolean;
  exchanges: readonly Exchange[];
  error: string | null;
  isMicOn: boolean;
}

/** One request for a reply, from `prepare` until it is remembered or dropped. */
type Reply = {
  readonly revision: number;
  readonly heard: string;
  readonly answerId: string;
  readonly soundAt: number | null;
  readonly isTyped: boolean;
  readonly controller: AbortController;
  /** What earlier answers left unanswered, once this one has taken it up. */
  before: string;
  seq: number;
  resumeRevision?: number;
  hasCommittedPrefix?: boolean;
  isAsked: boolean;
  isConfirmed: boolean;
  hasLine: boolean;
  /** Its first sound has begun, or its first words are shown where there is no voice. */
  isStarted: boolean;
  isCommitted: boolean;
  isCut: boolean;
  words: string;
  turn: InterviewerTurn | null;
  responseMs: number | null;
  isAudible: boolean;
};

const join = (...parts: string[]) => parts.map((part) => part.trim()).filter(Boolean).join(" ");
const isSameWords = (a: string, b: string) => wordsOf(a).join(" ") === wordsOf(b).join(" ");
const messageOf = (error: unknown) =>
  error instanceof Error ? error.message : "Something went wrong. Try again.";

export class AnyJobTalk {
  private readonly ports: TalkPorts;
  private readonly voice: Voice;
  private readonly hearing: AnswerHearing;
  private readonly closing = new AbortController();
  private readonly listeners = new Set<() => void>();
  private audio: TalkAudio | null = null;
  private machine: TurnState = openingTurn();
  private events: TurnEvent[] = [];
  private isStepping = false;
  private reply: Reply | null = null;
  private seq = 0;
  /** Said already, but never answered: it opens the next answer. */
  private carry = "";
  private lastCommit: Promise<void> = Promise.resolve();
  private isSpeaking = false;
  /** Never yet: at 0, a page younger than `TRAILING_MS` would send silence. */
  private lastSoundAt = Number.NEGATIVE_INFINITY;
  private waitedFor: number | null = null;
  private isWaiting = false;
  private newest: string | null = null;
  private isTypedNext = false;
  private view: TalkView;

  constructor(session: SessionView, ports: TalkPorts) {
    this.ports = ports;
    this.view = {
      session, status: "thinking", heard: "", canAnswer: false, exchanges: [], error: null, isMicOn: false,
    };
    this.voice = ports.createVoice(session.snapshot.language, {
      onStart: (isAudible) => {
        const isExpected = ports.hasVoice?.(session.snapshot.language) === false;
        if (!isAudible && !isExpected && ports.onExamFault) this.examFault("voice", this.reply);
        else this.onFirstSpeech(isAudible);
      },
      onError: ports.onExamFault ? () => this.examFault("voice", this.reply) : undefined,
      onIdle: () => this.step({ type: "spoken", at: ports.now() }),
    });
    this.hearing = new AnswerHearing({
      newId: ports.newId,
      send: (id, seq, pcm) => ports.api.hear(session.id, id, seq, pcm, this.closing.signal),
      words: (id, ms) => ports.api.heard(session.id, id, ms),
      onText: (id, text) => this.onHeard(id, text),
      onError: (error) => this.onHearingFailed(error),
    });
  }

  getView = (): TalkView => this.view;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /** The interviewer speaks first. Also asked again if the first try failed. */
  open(): void {
    if (this.isOver() || this.seq !== 0 || this.reply) return;
    this.askAgain({ seq: 0, revision: this.machine.revision, text: "" });
  }

  resume(session: ResumeSession, missedAsk?: ReplyAsk): void {
    const restored = resumePractice(session);
    this.seq = restored.seq;
    this.machine = initialTurn(restored.revision);
    this.publish({
      session, exchanges: restored.exchanges,
      status: restored.isFinished ? "finished" : "listening",
    });
    const ask = restored.ask ?? (missedAsk?.seq === restored.seq && {
      seq: restored.seq, revision: restored.revision, text: missedAsk.text,
    });
    if (!restored.isFinished && ask) this.askAgain(ask, session.pending_reply?.partial != null);
  }

  private askAgain(asked: ReplyAsk, hasCommittedPrefix = false): void {
    this.machine = openingTurn(asked.revision);
    this.reply = this.makeReply(asked.revision, asked.text, null);
    this.reply.resumeRevision = asked.resume_revision;
    this.reply.hasCommittedPrefix = hasCommittedPrefix;
    this.reply.isConfirmed = true;
    this.publish({ error: null });
    void this.ask(this.reply);
  }

  /** Send what was heard and typed as a finished answer. Talks over a reply that is playing. */
  answer(typed: string): void {
    if (this.isOver() || !this.canAnswer() || (this.ports.onExamFault && this.machine.phase !== "listening")) return;
    this.publish({ error: null });
    this.send(typed, this.ports.now(), true);
  }

  async startMicrophone(): Promise<void> {
    if (this.audio || this.isOver()) return;
    const audio = this.ports.createAudio();
    this.audio = audio;
    try {
      await audio.start({
        onChunk: (pcm) => this.hearing.add(
          pcm as Uint8Array<ArrayBuffer>,
          this.isSpeaking || this.ports.now() - this.lastSoundAt < TRAILING_MS,
        ),
        onFrame: ({ speaking, at }) => this.onFrame(speaking, at),
      });
    } catch (error) {
      if (this.audio !== audio) return;
      this.audio = null;
      this.examFault("listener", this.reply);
      this.publish({ error: `The microphone did not start: ${messageOf(error)} You can type instead.` });
      return;
    }
    if (this.audio !== audio) {
      void audio.stop();
      return;
    }
    this.publish({ isMicOn: true, error: null });
    this.syncMode();
  }

  /** What was heard stays, to be sent or added to by typing. */
  stopMicrophone(): void {
    void this.audio?.stop();
    this.audio = null;
    this.isSpeaking = false;
    if (this.machine.phase === "listening") {
      const said = this.said();
      this.listenAgain();
      this.carry = said;
    }
    this.publish({ isMicOn: false });
  }

  /** Stop talking and listening, and leave the transcript on the page. */
  finish(): void {
    if (this.isOver()) return;
    this.step({ type: "stop", at: this.ports.now() });
    this.stopMicrophone();
    this.voice.cancel();
    this.publish({ status: "finished" });
  }

  /** Release this page's microphone, speech, and reply stream. */
  detach(): void {
    if (this.closing.signal.aborted) return;
    this.closing.abort();
    this.reply?.controller.abort();
    this.voice.cancel();
    void this.audio?.stop();
    this.audio = null;
  }

  /** End the practice on the server as well. */
  async close(): Promise<void> {
    this.detach();
    await this.ports.api.end(this.view.session.id);
  }

  private isOver(): boolean {
    return this.closing.signal.aborted || this.view.status === "finished";
  }

  private canAnswer(): boolean {
    return this.seq > 0 || this.reply?.isCommitted === true;
  }

  private said(): string {
    return join(this.carry, this.machine.phase === "listening" ? this.machine.text : "");
  }

  private send(text: string, soundAt: number, isTyped: boolean): void {
    this.isTypedNext = isTyped;
    this.step({ type: "speech", at: soundAt });
    const whole = join(this.said(), text);
    this.carry = "";
    this.hearing.startAnswer();
    this.waitedFor = soundAt;
    this.step({ type: "silence", at: soundAt });
    // Time moves only with events: this one says the pause has already held.
    this.step({ type: "partial", at: soundAt + CONFIRM_SHORT_MS, text: whole });
    this.isTypedNext = false;
  }

  private onFrame(isSpeech: boolean, at: number): void {
    if (this.isOver() || (this.ports.onExamFault && this.machine.hasSpoken && this.machine.phase === "replying")) return;
    this.isSpeaking = isSpeech;
    if (isSpeech) this.lastSoundAt = this.ports.now();
    if (!this.canAnswer()) return;
    // While the newest words are being waited for, the pause does not count as held.
    if (!isSpeech && this.isWaiting && this.machine.preparedText !== null) return;
    this.step({ type: isSpeech ? "speech" : "silence", at });
  }

  private onHeard(answerId: string, text: string): void {
    if (this.isOver()) return;
    if (answerId === this.hearing.answerId) {
      if (this.isWaiting) this.newest = text;
      else this.step({ type: "partial", at: this.ports.now(), text });
      return;
    }
    // Words that were written down after the pause held. Until the interviewer has
    // said something, they still belong to the answer.
    const { reply } = this;
    const isLate = reply?.isConfirmed && reply.answerId === answerId && !this.machine.hasSpoken;
    if (!isLate || reply.soundAt === null || isSameWords(text, reply.heard)) return;
    if (reply.isCommitted) return;
    this.takeBack(reply, "");
    this.listenAgain();
    this.send(text, reply.soundAt, false);
  }

  private onHearingFailed(error: unknown): void {
    if (this.isOver() || !this.audio) return;
    this.stopMicrophone();
    this.examFault("listener", this.reply);
    this.publish({ error: `Your last words were not written down: ${messageOf(error)} You can type instead.` });
  }

  /** Events raised while one is handled wait for it. */
  private step(event: TurnEvent): void {
    if (this.isOver()) return;
    this.events.push(event);
    if (this.isStepping) return;
    this.isStepping = true;
    const isEnglish = this.view.session.snapshot.language === "English";
    try {
      for (let next = this.events.shift(); next; next = this.events.shift()) {
        const before = this.machine;
        const { state, actions } = stepTurn(before, next, isEnglish ? ENGLISH_TURN_WORDS : NO_TURN_WORDS);
        this.machine = state;
        for (const action of actions) this.act(action);
        const isShownChange =
          state.phase !== before.phase || state.text !== before.text || state.hasSpoken !== before.hasSpoken;
        if (actions.length > 0 || isShownChange) this.publish({});
      }
    } finally {
      this.isStepping = false;
    }
    this.syncMode();
    if (this.ports.onExamFault && this.reply && this.machine.phase === "listening") this.confirm(this.reply);
    if (this.reply?.isCommitted && this.reply.turn?.move === "close" && this.machine.phase === "listening") {
      if (this.ports.onExamFault) void this.lastCommit.then(() => this.finish());
      else this.finish();
    }
  }

  private act(action: TurnAction): void {
    switch (action.type) {
      case "prepare":
        this.reply = this.makeReply(action.revision, action.text, this.machine.quietSince);
        void this.prepare(this.reply);
        return;
      case "abandon":
        this.voice.cancel();
        this.dropDraft();
        return;
      case "ready":
        this.voice.ready?.(action.text);
        return;
      case "commit":
        this.hearing.startAnswer();
        if (!this.reply) return;
        this.reply.isConfirmed = true;
        this.confirm(this.reply);
        return;
      case "speak":
        this.voice.say(action.text);
        return;
      case "stopSpeaking":
        this.voice.cancel();
        this.cutReply();
    }
  }

  private makeReply(revision: number, heard: string, soundAt: number | null): Reply {
    return {
      revision, heard, soundAt, answerId: this.hearing.answerId, isTyped: this.isTypedNext,
      controller: new AbortController(), before: "", seq: this.seq, isAsked: false,
      isConfirmed: false, hasLine: false, isStarted: false, isCommitted: false, isCut: false,
      words: "", turn: null, responseMs: null, isAudible: false,
    };
  }

  private async prepare(reply: Reply): Promise<void> {
    if (this.audio && this.waitedFor !== reply.soundAt) {
      this.waitedFor = reply.soundAt;
      await this.waitForWords();
    }
    await this.ask(reply);
  }

  private async waitForWords(): Promise<void> {
    this.isWaiting = true;
    const until = this.ports.now() + TRANSCRIPT_WAIT_MS;
    await this.audio?.flush(TRANSCRIPT_WAIT_MS);
    await this.hearing.settled(Math.max(0, until - this.ports.now()));
    this.isWaiting = false;
    const { newest } = this;
    this.newest = null;
    if (newest !== null) this.step({ type: "partial", at: this.ports.now(), text: newest });
  }

  private async ask(reply: Reply): Promise<void> {
    await this.lastCommit;
    if (!this.isCurrent(reply)) return;
    reply.seq = this.seq;
    reply.before = this.carry;
    reply.isAsked = true;
    this.confirm(reply);
    const asked: ReplyAsk = {
      seq: reply.seq, revision: reply.revision, text: join(reply.before, reply.heard),
      resume_revision: reply.resumeRevision,
    };
    try {
      const lines = this.ports.api.reply(this.view.session.id, asked, reply.controller.signal);
      for await (const line of lines) {
        if (!this.isCurrent(reply)) return;
        this.take(reply, line);
      }
      if (this.isCurrent(reply) && !reply.turn) throw new Error("The reply stopped early.");
    } catch (error) {
      if (this.isCurrent(reply)) this.failReply(reply, error);
    }
  }

  private isCurrent(reply: Reply): boolean {
    return !this.isOver() && this.reply === reply;
  }

  /** A line for another answer, revision or job is never shown or spoken. */
  private take(reply: Reply, line: ReplyLine): void {
    if (line.type === "error") throw new Error(line.message);
    if (line.seq !== reply.seq || line.revision !== reply.revision) return;
    const at = this.ports.now();
    const { revision } = reply;
    if (line.type === "words") {
      reply.words += line.text;
    } else {
      const isOurs =
        line.turn.seq === reply.seq && line.turn.snapshot_id === this.view.session.snapshot_id;
      if (!isOurs) return;
      reply.turn = line.turn;
    }
    // The server knows this revision only once it has begun to answer it.
    reply.hasLine = true;
    this.confirm(reply);
    if (line.type === "words") {
      this.step({ type: "replyWords", at, revision, text: line.text });
      return;
    }
    if (!reply.words) this.step({ type: "replyWords", at, revision, text: line.turn.text });
    this.step({ type: "replyDone", at, revision });
    // A lesson's skills go on arriving, and the detail is empty once all are there.
    const { role_map: roleMap, detail } = this.view.session;
    if (!this.ports.onExamFault && (!roleMap || detail)) void this.refresh();
  }

  /** Once the pause has held: show the exchange, and have the server remember it. */
  private confirm(reply: Reply): void {
    if (!reply.isConfirmed || !reply.isAsked) return;
    this.carry = "";
    this.show(reply);
    // Until its first sound, someone who goes on talking has not been answered yet.
    if (!reply.hasLine || !reply.isStarted || reply.isCommitted) return;
    // Keep an exam reply pending until all its words have played, so a voice fault can replay it.
    if (this.ports.onExamFault && (!reply.turn || this.machine.phase !== "listening")) return;
    reply.isCommitted = true;
    this.lastCommit = this.ports.api.commit(this.view.session.id, reply.seq, reply.revision).then(
      () => {
        this.seq = reply.seq + 1;
        this.publish({});
      },
      (error: unknown) => {
        if (this.isOver()) return;
        reply.isCommitted = false;
        this.voice.cancel();
        this.failReply(reply, error);
      },
    );
  }

  private examFault(kind: ExamFault, reply: Reply | null): void {
    if (this.isOver() || !this.ports.onExamFault) return;
    const ask = reply?.isAsked
      ? { seq: reply.seq, revision: reply.revision, text: join(reply.before, reply.heard) }
      : undefined;
    this.ports.onExamFault(kind, ask);
  }

  private failReply(reply: Reply, error: unknown): void {
    if (this.ports.onExamFault) {
      this.examFault("model", reply);
      return;
    }
    this.publish({ error: `The interviewer could not answer: ${messageOf(error)}` });
    if (reply.isCommitted) {
      // Part of it was said and is remembered: finish saying that much.
      reply.isCut = true;
      this.show(reply);
      this.step({ type: "replyDone", at: this.ports.now(), revision: reply.revision });
      return;
    }
    if (reply.hasCommittedPrefix && this.reply === reply) {
      this.seq = reply.seq + 1;
      this.listenAgain();
      this.publish({});
      return;
    }
    const heardSince = this.reply === reply && this.machine.revision !== reply.revision ? this.said() : "";
    this.takeBack(reply, reply.heard);
    this.carry = join(this.carry, heardSince);
    if (this.reply === reply) this.listenAgain();
    this.publish({});
  }

  private cutReply(): void {
    const { reply } = this;
    if (!reply) return;
    this.dropDraft();
    reply.isCut = true;
    if (reply.isCommitted) this.show(reply);
    else if (reply.hasCommittedPrefix) this.seq = reply.seq + 1;
    else this.takeBack(reply, reply.heard);
  }

  /** The answer was never replied to, so its words go in front of the next one. */
  private takeBack(reply: Reply, heard: string): void {
    const isTakenUp = reply.isConfirmed && reply.isAsked;
    this.carry = isTakenUp ? join(reply.before, heard, this.carry) : join(this.carry, heard);
    const exchanges = this.view.exchanges.filter(({ revision }) => revision !== reply.revision);
    this.publish({ exchanges });
  }

  private dropDraft(): void {
    this.reply?.controller.abort();
    this.reply = null;
  }

  private listenAgain(): void {
    this.dropDraft();
    this.machine = initialTurn(this.machine.revision + 1);
    this.newest = null;
    this.hearing.startAnswer();
    this.syncMode();
  }

  private onFirstSpeech(isAudible: boolean): void {
    const { reply } = this;
    if (!reply || reply.isStarted) return;
    reply.isStarted = true;
    if (reply.soundAt !== null) {
      reply.responseMs = Math.round(this.ports.now() - reply.soundAt);
      reply.isAudible = isAudible;
    }
    this.confirm(reply);
    this.show(reply);
    this.syncMode();
  }

  private show(reply: Reply): void {
    const { revision, before, heard, words, turn, responseMs, isAudible, isTyped, isCut } = reply;
    const shown: Exchange = {
      revision, answer: join(before, heard), reply: turn?.text ?? words, because: turn?.because ?? "",
      step: turn?.step ?? null, skillId: turn?.skill_id ?? null,
      responseMs, isAudible, isTyped, isCut,
    };
    const { exchanges } = this.view;
    const known = exchanges.find((exchange) => exchange.revision === revision);
    if (reply.hasCommittedPrefix && !shown.reply) return;
    this.publish({
      exchanges: known
        ? exchanges.map((exchange) => (exchange.revision === revision ? shown : exchange))
        : [...exchanges, shown],
    });
  }

  private async refresh(): Promise<void> {
    try {
      const session = await this.ports.api.read(this.view.session.id);
      if (!this.isOver()) this.publish({ session });
    } catch {
      // Only the list of skills waits on this, and the next reply asks again.
    }
  }

  private syncMode(): void {
    if (!this.audio || !this.view.isMicOn) return;
    const isTalkedTo = this.machine.phase === "replying" && this.reply?.isStarted === true;
    const mode: WorkletMode = isTalkedTo ? "barge_in" : "listening";
    if (this.audio.getMode() !== mode) this.audio.setMode(mode);
  }

  private publish(change: Partial<TalkView>): void {
    if (this.closing.signal.aborted) return;
    const { phase, hasSpoken } = this.machine;
    const status = phase === "replying" ? (hasSpoken ? "speaking" : "thinking") : "listening";
    const { reply } = this;
    const isUnshown = phase === "replying" && reply !== null && !reply.isAsked;
    this.view = {
      ...this.view,
      status: this.view.status === "finished" ? "finished" : status,
      heard: isUnshown ? join(this.carry, reply.heard) : this.said(),
      canAnswer: this.canAnswer(),
      ...change,
    };
    for (const listener of this.listeners) listener();
  }
}
