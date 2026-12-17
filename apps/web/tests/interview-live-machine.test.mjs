// Unit tests for the live mock interview conversation state machine.
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  findUnansweredQuestionSeq,
  hasTurnForAnswer,
  initialMachineState,
  interviewMachineReducer,
  planRecovery,
  shouldCaptureAudio,
  shouldListenForBargeIn,
  toCheckpoint,
} from "../src/lib/interview-live-machine.ts";
import {
  InterviewLiveApiError,
  isAudioChunkConflict,
  isRetryableAudioError,
  uploadAudioChunkWithRetry,
} from "../src/lib/interview-live.ts";

function run(actions, start = initialMachineState()) {
  return actions.reduce((state, action) => interviewMachineReducer(state, action), start);
}

describe("happy-path phase transitions", () => {
  test("IDLE -> PREPARING -> THINKING -> SPEAKING -> LISTENING -> TRANSCRIBING -> THINKING -> COMPLETED", () => {
    let state = initialMachineState();
    assert.equal(state.phase, "IDLE");
    assert.equal(toCheckpoint(state), null);

    state = interviewMachineReducer(state, { type: "PREPARE_START" });
    assert.equal(state.phase, "PREPARING");
    assert.equal(toCheckpoint(state), null);

    state = interviewMachineReducer(state, { type: "SESSION_STARTED", sessionId: "sess-1" });
    assert.equal(state.phase, "THINKING");
    assert.equal(state.sessionId, "sess-1");
    assert.deepEqual(toCheckpoint(state), { phase: "THINKING", open_answer_id: null });

    state = interviewMachineReducer(state, {
      type: "QUESTION_RECEIVED",
      questionSeq: 0,
      speak: true,
    });
    assert.equal(state.phase, "SPEAKING");
    assert.equal(state.currentQuestionSeq, 0);
    assert.equal(shouldCaptureAudio(state), false);
    assert.equal(shouldListenForBargeIn(state), true);

    state = interviewMachineReducer(state, { type: "SPEAK_FINISHED", openAnswerId: "ans-1" });
    assert.equal(state.phase, "LISTENING");
    assert.equal(state.openAnswerId, "ans-1");
    assert.equal(shouldCaptureAudio(state), true);
    assert.equal(shouldListenForBargeIn(state), false);
    assert.deepEqual(toCheckpoint(state), { phase: "LISTENING", open_answer_id: "ans-1" });

    state = interviewMachineReducer(state, {
      type: "AUDIO_CHUNK_ACK",
      partial: {
        answerId: "ans-1",
        seq: 0,
        text: "I led the migration",
        stableText: "I led",
        audioS: 0.6,
      },
    });
    assert.equal(state.phase, "LISTENING");
    assert.equal(state.audioSentForOpenAnswer, true);
    assert.equal(state.lastUploadedSeq, 0);
    assert.equal(state.partial?.stableText, "I led");

    state = interviewMachineReducer(state, { type: "END_OF_ANSWER" });
    assert.equal(state.phase, "TRANSCRIBING");
    assert.equal(shouldCaptureAudio(state), false);

    state = interviewMachineReducer(state, { type: "ANSWER_FINALIZED" });
    assert.equal(state.phase, "THINKING");
    assert.equal(state.openAnswerId, null);
    assert.equal(state.audioSentForOpenAnswer, false);
    assert.equal(state.partial, null);

    state = interviewMachineReducer(state, { type: "COMPLETE" });
    assert.equal(state.phase, "COMPLETED");
    assert.equal(shouldCaptureAudio(state), false);
  });

  test("text-only fallback transitions THINKING directly to LISTENING when speak is false", () => {
    const state = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-text-only" },
    ]);
    assert.equal(state.phase, "LISTENING");
    assert.equal(state.openAnswerId, "ans-text-only");
    assert.equal(state.currentQuestionSeq, 0);
  });

  test("PREPARE_FAILED returns cleanly to IDLE with error message", () => {
    const state = run([
      { type: "PREPARE_START" },
      { type: "PREPARE_FAILED", error: "API unreachable" },
    ]);
    assert.equal(state.phase, "IDLE");
    assert.equal(state.error, "API unreachable");
  });

  test("FINALIZE_FAILED returns to LISTENING with error so user can retry or type", () => {
    const state = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: true },
      { type: "SPEAK_FINISHED", openAnswerId: "ans-1" },
      { type: "END_OF_ANSWER" },
      { type: "FINALIZE_FAILED", error: "Temporary transcription error" },
    ]);
    assert.equal(state.phase, "LISTENING");
    assert.equal(state.openAnswerId, "ans-1");
    assert.equal(state.error, "Temporary transcription error");
  });
});

describe("half-duplex, barge-in, replay, and retake", () => {
  test("BARGE_IN interrupts SPEAKING and opens LISTENING with bargedIn flag", () => {
    const speaking = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: true },
    ]);
    assert.equal(shouldCaptureAudio(speaking), false);
    assert.equal(shouldListenForBargeIn(speaking), true);

    const listening = interviewMachineReducer(speaking, {
      type: "BARGE_IN",
      openAnswerId: "ans-barge",
    });
    assert.equal(listening.phase, "LISTENING");
    assert.equal(listening.bargedIn, true);
    assert.equal(listening.openAnswerId, "ans-barge");
    assert.equal(shouldCaptureAudio(listening), true);
  });

  test("BARGE_IN is ignored outside SPEAKING", () => {
    const listening = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-1" },
    ]);
    const unchanged = interviewMachineReducer(listening, {
      type: "BARGE_IN",
      openAnswerId: "ans-other",
    });
    assert.equal(unchanged, listening);
  });

  test("REPLAY_QUESTION mutes capture while re-speaking and preserves openAnswerId", () => {
    const state = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: true },
      { type: "SPEAK_FINISHED", openAnswerId: "ans-1" },
      {
        type: "AUDIO_CHUNK_ACK",
        partial: { answerId: "ans-1", seq: 0, text: "hello", stableText: "", audioS: 0.6 },
      },
      { type: "REPLAY_QUESTION" },
    ]);
    assert.equal(state.phase, "SPEAKING");
    assert.equal(shouldCaptureAudio(state), false);
    assert.equal(state.openAnswerId, "ans-1");

    const resumed = interviewMachineReducer(state, {
      type: "SPEAK_FINISHED",
      openAnswerId: "ans-ignored",
    });
    assert.equal(resumed.phase, "LISTENING");
    assert.equal(resumed.openAnswerId, "ans-1");
    assert.equal(resumed.audioSentForOpenAnswer, true);
  });

  test("DISCARD_ANSWER resets openAnswerId and clears live partial for retake", () => {
    const state = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-1" },
      {
        type: "AUDIO_CHUNK_ACK",
        partial: { answerId: "ans-1", seq: 1, text: "wrong start", stableText: "wrong", audioS: 1.2 },
      },
      { type: "DISCARD_ANSWER", nextOpenAnswerId: "ans-2" },
    ]);
    assert.equal(state.phase, "LISTENING");
    assert.equal(state.openAnswerId, "ans-2");
    assert.equal(state.audioSentForOpenAnswer, false);
    assert.equal(state.lastUploadedSeq, -1);
    assert.equal(state.partial, null);
  });

  test("AUDIO_CHUNK_ACK ignores stale answerIds", () => {
    const state = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-2" },
      {
        type: "AUDIO_CHUNK_ACK",
        partial: { answerId: "ans-1", seq: 0, text: "stale", stableText: "", audioS: 0.6 },
      },
    ]);
    assert.equal(state.audioSentForOpenAnswer, false);
    assert.equal(state.partial, null);
  });
});

describe("pause and resume from every phase", () => {
  const pausableSetup = [
    {
      name: "SPEAKING",
      actions: [
        { type: "PREPARE_START" },
        { type: "SESSION_STARTED", sessionId: "sess-1" },
        { type: "QUESTION_RECEIVED", questionSeq: 0, speak: true },
      ],
    },
    {
      name: "LISTENING",
      actions: [
        { type: "PREPARE_START" },
        { type: "SESSION_STARTED", sessionId: "sess-1" },
        { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-1" },
      ],
    },
    {
      name: "TRANSCRIBING",
      actions: [
        { type: "PREPARE_START" },
        { type: "SESSION_STARTED", sessionId: "sess-1" },
        { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-1" },
        { type: "END_OF_ANSWER" },
      ],
    },
    {
      name: "THINKING",
      actions: [
        { type: "PREPARE_START" },
        { type: "SESSION_STARTED", sessionId: "sess-1" },
      ],
    },
  ];

  for (const scenario of pausableSetup) {
    test(`pauses from ${scenario.name} and resumes back to ${scenario.name}`, () => {
      const before = run(scenario.actions);
      assert.equal(before.phase, scenario.name);

      const paused = interviewMachineReducer(before, { type: "PAUSE" });
      assert.equal(paused.phase, "PAUSED");
      assert.equal(paused.pausedFrom, scenario.name);
      assert.equal(shouldCaptureAudio(paused), false);
      assert.equal(shouldListenForBargeIn(paused), false);

      // Idempotent second pause
      assert.equal(interviewMachineReducer(paused, { type: "PAUSE" }), paused);

      const resumed = interviewMachineReducer(paused, {
        type: "RESUME",
        openAnswerId: "ans-fallback",
      });
      const expectedPhase = scenario.name === "TRANSCRIBING" ? "THINKING" : scenario.name;
      assert.equal(resumed.phase, expectedPhase);
      assert.equal(resumed.pausedFrom, null);
      if (scenario.name === "LISTENING") {
        assert.equal(resumed.openAnswerId, "ans-fallback");
      } else {
        assert.equal(resumed.openAnswerId, null);
      }
    });
  }

  test("RESUME into LISTENING rotates openAnswerId and resets all per-answer flags", () => {
    const active = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: true },
      { type: "BARGE_IN", openAnswerId: "ans-revoked" },
      {
        type: "AUDIO_CHUNK_ACK",
        partial: {
          answerId: "ans-revoked",
          seq: 2,
          text: "partial",
          stableText: "partial",
          audioS: 1.8,
        },
      },
      { type: "AUDIO_ANSWER_CLOSED", answerId: "ans-revoked" },
    ]);
    assert.equal(active.audioSentForOpenAnswer, true);
    assert.equal(active.audioClosedForOpenAnswer, true);
    assert.equal(active.lastUploadedSeq, 2);
    assert.ok(active.partial !== null);
    assert.equal(active.bargedIn, true);

    const paused = interviewMachineReducer(active, { type: "PAUSE" });
    assert.equal(paused.phase, "PAUSED");
    assert.equal(paused.openAnswerId, null);
    assert.equal(paused.audioSentForOpenAnswer, false);
    assert.equal(paused.audioClosedForOpenAnswer, false);
    assert.equal(paused.lastUploadedSeq, -1);
    assert.equal(paused.partial, null);
    assert.equal(paused.bargedIn, false);

    const resumed = interviewMachineReducer(paused, {
      type: "RESUME",
      openAnswerId: "ans-fresh",
    });
    assert.equal(resumed.phase, "LISTENING");
    assert.equal(resumed.openAnswerId, "ans-fresh");
    assert.equal(resumed.audioSentForOpenAnswer, false);
    assert.equal(resumed.audioClosedForOpenAnswer, false);
    assert.equal(resumed.lastUploadedSeq, -1);
    assert.equal(resumed.partial, null);
    assert.equal(resumed.bargedIn, false);
    assert.equal(shouldCaptureAudio(resumed), true);

    // Even if a PAUSED state still carries a stale openAnswerId, RESUME never reuses it.
    const stalePaused = {
      ...paused,
      openAnswerId: "ans-stale",
      audioSentForOpenAnswer: true,
      audioClosedForOpenAnswer: true,
      lastUploadedSeq: 4,
      partial: active.partial,
    };
    const resumedFromStale = interviewMachineReducer(stalePaused, {
      type: "RESUME",
      openAnswerId: "ans-fresh-2",
    });
    assert.equal(resumedFromStale.openAnswerId, "ans-fresh-2");
    assert.equal(resumedFromStale.audioSentForOpenAnswer, false);
    assert.equal(resumedFromStale.audioClosedForOpenAnswer, false);
    assert.equal(resumedFromStale.lastUploadedSeq, -1);
    assert.equal(resumedFromStale.partial, null);
  });

  test("REPLAY_QUESTION -> PAUSE -> RESUME -> SPEAK_FINISHED/BARGE_IN uses a fresh answer id", () => {
    const pausedDuringReplay = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-revoked" },
      { type: "REPLAY_QUESTION" },
      { type: "PAUSE" },
    ]);
    assert.equal(pausedDuringReplay.phase, "PAUSED");
    assert.equal(pausedDuringReplay.pausedFrom, "SPEAKING");
    assert.equal(pausedDuringReplay.openAnswerId, null);

    const resumed = interviewMachineReducer(pausedDuringReplay, {
      type: "RESUME",
      openAnswerId: "ans-unused-while-speaking",
    });
    assert.equal(resumed.phase, "SPEAKING");
    assert.equal(resumed.openAnswerId, null);

    const finished = interviewMachineReducer(resumed, {
      type: "SPEAK_FINISHED",
      openAnswerId: "ans-after-replay",
    });
    assert.equal(finished.openAnswerId, "ans-after-replay");

    const barged = interviewMachineReducer(resumed, {
      type: "BARGE_IN",
      openAnswerId: "ans-barge-after-replay",
    });
    assert.equal(barged.openAnswerId, "ans-barge-after-replay");
  });

  test("TRANSCRIBING -> PAUSE -> late ANSWER_FINALIZED -> RESUME -> QUESTION_RECEIVED reaches LISTENING with a fresh id", () => {
    const transcribing = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-1" },
      { type: "END_OF_ANSWER" },
    ]);
    assert.equal(transcribing.phase, "TRANSCRIBING");

    const paused = interviewMachineReducer(transcribing, { type: "PAUSE" });
    assert.equal(paused.phase, "PAUSED");
    assert.equal(paused.pausedFrom, "TRANSCRIBING");
    assert.equal(paused.openAnswerId, null);

    // Late ANSWER_FINALIZED while paused is ignored and does not overwrite pausedFrom.
    const afterLate = interviewMachineReducer(paused, { type: "ANSWER_FINALIZED" });
    assert.equal(afterLate.phase, "PAUSED");
    assert.equal(afterLate.pausedFrom, "TRANSCRIBING");

    const resumed = interviewMachineReducer(afterLate, {
      type: "RESUME",
      openAnswerId: "ans-2",
    });
    assert.equal(resumed.phase, "THINKING");
    assert.equal(resumed.pausedFrom, null);
    assert.equal(resumed.openAnswerId, null);

    const listening = interviewMachineReducer(resumed, {
      type: "QUESTION_RECEIVED",
      questionSeq: 0,
      speak: false,
      openAnswerId: "ans-3",
    });
    assert.equal(listening.phase, "LISTENING");
    assert.equal(listening.openAnswerId, "ans-3");
    assert.equal(shouldCaptureAudio(listening), true);
  });

  test("PAUSE is ignored in IDLE, PREPARING, RECOVERING, and COMPLETED", () => {
    const idle = initialMachineState();
    assert.equal(interviewMachineReducer(idle, { type: "PAUSE" }), idle);

    const preparing = interviewMachineReducer(idle, { type: "PREPARE_START" });
    assert.equal(interviewMachineReducer(preparing, { type: "PAUSE" }), preparing);

    const recovering = interviewMachineReducer(idle, {
      type: "RECOVERY_START",
      sessionId: "sess-1",
    });
    assert.equal(interviewMachineReducer(recovering, { type: "PAUSE" }), recovering);

    const completed = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "COMPLETE" },
    ]);
    assert.equal(interviewMachineReducer(completed, { type: "PAUSE" }), completed);
  });
});

describe("mic permission denied and input mode", () => {
  test("MIC_DENIED switches to typed mode and disables voice capture", () => {
    const state = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-1" },
      { type: "MIC_DENIED" },
    ]);
    assert.equal(state.micDenied, true);
    assert.equal(state.inputMode, "typed");
    assert.equal(shouldCaptureAudio(state), false);
    assert.ok(state.error?.includes("Microphone permission"));
  });
});

describe("recovery planning and transitions", () => {
  test("finalizes open_answer_id when audio was sent on an active session", () => {
    const session = {
      id: "sess-1",
      state: "active",
      turns: [{ seq: 0, kind: "question" }],
      checkpoint: { phase: "LISTENING", open_answer_id: "ans-open" },
    };
    const plan = planRecovery(session, true);
    assert.equal(plan.action, "finalize_open_answer");
    assert.equal(plan.openAnswerId, "ans-open");
    assert.equal(plan.questionSeq, 0);

    const state = run([
      { type: "RECOVERY_START", sessionId: "sess-1" },
      { type: "RECOVERY_LOADED", session, hasBufferedAudio: true },
      { type: "RECOVERY_COMPLETE", nextPhase: "THINKING", openAnswerId: null },
    ]);
    assert.equal(state.phase, "THINKING");
    assert.equal(state.openAnswerId, null);
    assert.equal(state.recovery, null);
  });

  test("discards open_answer_id when no audio was sent on an active session", () => {
    const session = {
      id: "sess-1",
      state: "active",
      turns: [{ seq: 0, kind: "question" }],
      checkpoint: { phase: "LISTENING", open_answer_id: "ans-empty" },
    };
    const plan = planRecovery(session, false);
    assert.equal(plan.action, "discard_open_answer");
    assert.equal(plan.openAnswerId, "ans-empty");
    assert.equal(plan.questionSeq, 0);
  });

  test("skips finalize/discard when open_answer_id is already stored in turns", () => {
    const session = {
      id: "sess-1",
      state: "active",
      turns: [
        { seq: 0, kind: "question" },
        { seq: 1, answer_id: "ans-done", question_seq: 0 },
      ],
      checkpoint: { phase: "TRANSCRIBING", open_answer_id: "ans-done" },
    };
    assert.equal(hasTurnForAnswer(session.turns, "ans-done"), true);
    assert.equal(findUnansweredQuestionSeq(session.turns), null);
    const plan = planRecovery(session, true);
    assert.equal(plan.action, "fetch_next");
    assert.equal(plan.openAnswerId, null);
  });

  test("recovers a paused session directly into PAUSED, discarding revoked checkpoint answer id", () => {
    const session = {
      id: "sess-2",
      state: "paused",
      turns: [{ seq: 0, kind: "question" }],
      checkpoint: { phase: "LISTENING", open_answer_id: "ans-paused" },
    };
    const plan = planRecovery(session, true);
    assert.equal(plan.action, "none");
    assert.equal(plan.nextPhase, "PAUSED");
    assert.equal(plan.pausedFrom, "LISTENING");
    assert.equal(plan.openAnswerId, null);

    const state = run([
      { type: "RECOVERY_START", sessionId: "sess-2" },
      { type: "RECOVERY_LOADED", session, hasBufferedAudio: true },
      {
        type: "RECOVERY_COMPLETE",
        nextPhase: "PAUSED",
        currentQuestionSeq: 0,
        openAnswerId: "ans-paused",
        pausedFrom: "LISTENING",
        audioSentForOpenAnswer: true,
      },
    ]);
    assert.equal(state.phase, "PAUSED");
    assert.equal(state.pausedFrom, "LISTENING");
    assert.equal(state.openAnswerId, null);
    assert.equal(state.audioSentForOpenAnswer, false);

    const resumed = interviewMachineReducer(state, {
      type: "RESUME",
      openAnswerId: "ans-after-reload",
    });
    assert.equal(resumed.phase, "LISTENING");
    assert.equal(resumed.openAnswerId, "ans-after-reload");
    assert.equal(resumed.audioSentForOpenAnswer, false);
    assert.equal(resumed.audioClosedForOpenAnswer, false);
    assert.equal(shouldCaptureAudio(resumed), true);
  });

  test("recovers a completed session into COMPLETED to load its report", () => {
    const session = {
      id: "sess-3",
      state: "completed",
      turns: [
        { seq: 0, kind: "question" },
        { seq: 1, answer_id: "ans-1", question_seq: 0 },
      ],
      checkpoint: { phase: "COMPLETED", open_answer_id: null },
    };
    const plan = planRecovery(session, false);
    assert.equal(plan.action, "load_report");
    assert.equal(plan.nextPhase, "COMPLETED");
  });

  test("RECOVERY_FAILED returns cleanly to IDLE with error", () => {
    const state = run([
      { type: "RECOVERY_START", sessionId: "missing" },
      { type: "RECOVERY_FAILED", error: "No such interview session." },
    ]);
    assert.equal(state.phase, "IDLE");
    assert.equal(state.error, "No such interview session.");
  });
});

describe("409 invalid_state audio chunk finality and retry policy", () => {
  test("AUDIO_ANSWER_CLOSED stops capture without marking connection offline", () => {
    const listening = run([
      { type: "PREPARE_START" },
      { type: "SESSION_STARTED", sessionId: "sess-1" },
      { type: "QUESTION_RECEIVED", questionSeq: 0, speak: false, openAnswerId: "ans-1" },
      { type: "CONNECTION_STATUS", status: "retrying" },
    ]);
    assert.equal(shouldCaptureAudio(listening), true);

    const closed = interviewMachineReducer(listening, {
      type: "AUDIO_ANSWER_CLOSED",
      answerId: "ans-1",
    });
    assert.equal(closed.audioClosedForOpenAnswer, true);
    assert.equal(shouldCaptureAudio(closed), false);
    assert.equal(closed.connection, "online");
    assert.equal(closed.error, null);

    // Late ACK for the closed answer is ignored
    const afterStaleAck = interviewMachineReducer(closed, {
      type: "AUDIO_CHUNK_ACK",
      partial: { answerId: "ans-1", seq: 2, text: "late", stableText: "", audioS: 1.2 },
    });
    assert.equal(afterStaleAck, closed);

    // Closing an unrelated answerId is ignored
    const unrelated = interviewMachineReducer(listening, {
      type: "AUDIO_ANSWER_CLOSED",
      answerId: "ans-other",
    });
    assert.equal(unrelated, listening);

    // Retaking with a fresh answerId re-enables audio capture
    const retaken = interviewMachineReducer(closed, {
      type: "DISCARD_ANSWER",
      nextOpenAnswerId: "ans-2",
    });
    assert.equal(retaken.audioClosedForOpenAnswer, false);
    assert.equal(shouldCaptureAudio(retaken), true);
  });

  test("409 invalid_state is final: no retries and no offline callback", async () => {
    const conflict = new InterviewLiveApiError(
      "Audio answer is already finalized or discarded.",
      409,
      "invalid_state",
    );
    assert.equal(isAudioChunkConflict(conflict), true);
    assert.equal(isRetryableAudioError(conflict), false);
    assert.equal(isRetryableAudioError(new InterviewLiveApiError("Bad request", 400)), false);
    assert.equal(isRetryableAudioError(new InterviewLiveApiError("Rate limited", 429)), false);
    assert.equal(isRetryableAudioError(new InterviewLiveApiError("Timeout", 408)), false);
    assert.equal(isRetryableAudioError(new InterviewLiveApiError("Server error", 503)), true);
    assert.equal(isRetryableAudioError(new TypeError("Failed to fetch")), true);

    let attempts = 0;
    let failedCallbacks = 0;
    await assert.rejects(
      () =>
        uploadAudioChunkWithRetry("sess-1", "ans-1", 2, new Uint8Array(64), {
          maxRetries: 3,
          baseDelayMs: 1,
          uploadFn: async () => {
            attempts += 1;
            throw conflict;
          },
          onAttemptFailed: () => {
            failedCallbacks += 1;
          },
        }),
      (err) => err === conflict,
    );
    assert.equal(attempts, 1);
    assert.equal(failedCallbacks, 0);
  });

  test("network errors and 5xx retry with the same seq up to maxRetries and recover", async () => {
    const seenSeqs = [];
    const failStates = [];
    let recovered = 0;

    const result = await uploadAudioChunkWithRetry("sess-1", "ans-1", 4, new Uint8Array(64), {
      maxRetries: 3,
      baseDelayMs: 1,
      uploadFn: async (_sid, aid, seq) => {
        seenSeqs.push(seq);
        if (seenSeqs.length === 1) throw new TypeError("Network error");
        if (seenSeqs.length === 2) throw new InterviewLiveApiError("Bad gateway", 502);
        return { answer_id: aid, seq, text: "hello", stable_text: "hello", audio_s: 0.6 };
      },
      onAttemptFailed: (attempt, _err, exhausted) => {
        failStates.push({ attempt, exhausted });
      },
      onRecovered: () => {
        recovered += 1;
      },
    });

    assert.deepEqual(seenSeqs, [4, 4, 4]);
    assert.deepEqual(failStates, [
      { attempt: 1, exhausted: false },
      { attempt: 2, exhausted: false },
    ]);
    assert.equal(recovered, 1);
    assert.equal(result.seq, 4);
  });

  test("exhausted 5xx retries report exhausted=true on the final attempt", async () => {
    let attempts = 0;
    const failStates = [];
    await assert.rejects(
      () =>
        uploadAudioChunkWithRetry("sess-1", "ans-1", 1, new Uint8Array(64), {
          maxRetries: 3,
          baseDelayMs: 1,
          uploadFn: async () => {
            attempts += 1;
            throw new InterviewLiveApiError("Service unavailable", 503);
          },
          onAttemptFailed: (attempt, _err, exhausted) => {
            failStates.push({ attempt, exhausted });
          },
        }),
      (err) => err instanceof InterviewLiveApiError && err.status === 503,
    );
    assert.equal(attempts, 4);
    assert.deepEqual(failStates, [
      { attempt: 1, exhausted: false },
      { attempt: 2, exhausted: false },
      { attempt: 3, exhausted: false },
      { attempt: 4, exhausted: true },
    ]);
  });
});
