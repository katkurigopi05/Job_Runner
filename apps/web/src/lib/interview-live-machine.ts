/**
 * Pure conversation state machine for the live mock interview.
 *
 * Kept free of runtime imports so Node's native test runner (`node --test`)
 * executes it directly with type stripping.
 */

import type { LiveDelivery } from "@/lib/interview-live-insights";

export type Phase =
  | "IDLE"
  | "PREPARING"
  | "SPEAKING"
  | "LISTENING"
  | "TRANSCRIBING"
  | "THINKING"
  | "PAUSED"
  | "RECOVERING"
  | "COMPLETED";

export type SessionState = "created" | "active" | "paused" | "completed";
export type InputMode = "voice" | "typed";
export type ConnectionStatus = "online" | "retrying" | "offline";

export interface PartialState {
  answerId: string;
  seq: number;
  text: string;
  stableText: string;
  audioS: number;
  live?: LiveDelivery | null;
}

export interface RecoveryPlan {
  action: "none" | "finalize_open_answer" | "discard_open_answer" | "fetch_next" | "load_report";
  nextPhase: Phase;
  pausedFrom: Phase | null;
  openAnswerId: string | null;
  questionSeq: number | null;
}

export interface MachineCheckpoint {
  phase: Phase;
  open_answer_id: string | null;
}

export interface RecoveryTurnLike {
  seq: number;
  kind?: "question" | "followup" | "closing";
  answer_id?: string;
  question_seq?: number;
}

export interface RecoverySessionLike {
  id: string;
  state: SessionState;
  turns: readonly RecoveryTurnLike[];
  checkpoint: MachineCheckpoint;
}

export interface InterviewMachineState {
  phase: Phase;
  pausedFrom: Phase | null;
  sessionId: string | null;
  currentQuestionSeq: number | null;
  openAnswerId: string | null;
  audioSentForOpenAnswer: boolean;
  /** True when the API returned 409 invalid_state for openAnswerId (already finalized/discarded). */
  audioClosedForOpenAnswer: boolean;
  lastUploadedSeq: number;
  partial: PartialState | null;
  bargedIn: boolean;
  inputMode: InputMode;
  micDenied: boolean;
  connection: ConnectionStatus;
  recovery: RecoveryPlan | null;
  error: string | null;
}

export type InterviewMachineAction =
  | { type: "PREPARE_START" }
  | { type: "SESSION_STARTED"; sessionId: string }
  | { type: "PREPARE_FAILED"; error: string }
  | { type: "QUESTION_RECEIVED"; questionSeq: number; speak: boolean; openAnswerId?: string }
  | { type: "SPEAK_FINISHED"; openAnswerId: string }
  | { type: "BARGE_IN"; openAnswerId: string }
  | { type: "REPLAY_QUESTION" }
  | { type: "AUDIO_CHUNK_ACK"; partial: PartialState }
  | { type: "AUDIO_ANSWER_CLOSED"; answerId: string }
  | { type: "END_OF_ANSWER" }
  | { type: "DISCARD_ANSWER"; nextOpenAnswerId: string }
  | { type: "ANSWER_FINALIZED" }
  | { type: "FINALIZE_FAILED"; error: string }
  | { type: "PAUSE" }
  | { type: "RESUME"; openAnswerId?: string }
  | { type: "RECOVERY_START"; sessionId: string }
  | { type: "RECOVERY_LOADED"; session: RecoverySessionLike; hasBufferedAudio: boolean }
  | {
      type: "RECOVERY_COMPLETE";
      nextPhase: Phase;
      currentQuestionSeq?: number | null;
      openAnswerId?: string | null;
      pausedFrom?: Phase | null;
      audioSentForOpenAnswer?: boolean;
    }
  | { type: "RECOVERY_FAILED"; error: string }
  | { type: "COMPLETE" }
  | { type: "SET_INPUT_MODE"; mode: InputMode }
  | { type: "MIC_DENIED"; error?: string }
  | { type: "CONNECTION_STATUS"; status: ConnectionStatus }
  | { type: "SET_ERROR"; error: string }
  | { type: "CLEAR_ERROR" }
  | { type: "RESET" };

const PAUSABLE_PHASES = new Set<Phase>(["SPEAKING", "LISTENING", "TRANSCRIBING", "THINKING"]);
const CHECKPOINT_PHASES = new Set<Phase>([
  "SPEAKING",
  "LISTENING",
  "TRANSCRIBING",
  "THINKING",
  "PAUSED",
  "COMPLETED",
]);

export function initialMachineState(): InterviewMachineState {
  return {
    phase: "IDLE",
    pausedFrom: null,
    sessionId: null,
    currentQuestionSeq: null,
    openAnswerId: null,
    audioSentForOpenAnswer: false,
    audioClosedForOpenAnswer: false,
    lastUploadedSeq: -1,
    partial: null,
    bargedIn: false,
    inputMode: "voice",
    micDenied: false,
    connection: "online",
    recovery: null,
    error: null,
  };
}

export function findUnansweredQuestionSeq(turns: readonly RecoveryTurnLike[]): number | null {
  const answered = new Set<number>();
  for (const turn of turns) {
    if (turn.answer_id && typeof turn.question_seq === "number") {
      answered.add(turn.question_seq);
    }
  }
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const turn = turns[i];
    if (turn.kind && !answered.has(turn.seq)) {
      return turn.seq;
    }
  }
  return null;
}

export function hasTurnForAnswer(turns: readonly RecoveryTurnLike[], answerId: string): boolean {
  return turns.some((turn) => turn.answer_id === answerId);
}

/**
 * Compute what the browser must do when reloading a session from `GET /sessions/{id}`.
 *
 * Note: `finalize` and `DELETE .../audio` require an active session on the API, so
 * a paused session preserves its open answer without issuing active-only mutations.
 */
export function planRecovery(
  session: RecoverySessionLike,
  hasBufferedAudio: boolean,
): RecoveryPlan {
  if (session.state === "completed") {
    return {
      action: "load_report",
      nextPhase: "COMPLETED",
      pausedFrom: null,
      openAnswerId: null,
      questionSeq: null,
    };
  }

  const unansweredSeq = findUnansweredQuestionSeq(session.turns);
  const rawOpenId = session.checkpoint?.open_answer_id ?? null;
  const openStillPending =
    rawOpenId !== null && !hasTurnForAnswer(session.turns, rawOpenId) ? rawOpenId : null;

  if (session.state === "paused") {
    const savedPhase = session.checkpoint?.phase;
    const pausedFrom: Phase =
      savedPhase && PAUSABLE_PHASES.has(savedPhase)
        ? savedPhase
        : openStillPending
          ? "LISTENING"
          : "THINKING";
    // The API discards and revokes the open answer's audio buffer on pause,
    // so never carry a revoked checkpoint open_answer_id back into the machine.
    return {
      action: "none",
      nextPhase: "PAUSED",
      pausedFrom,
      openAnswerId: null,
      questionSeq: unansweredSeq,
    };
  }

  if (session.state === "created") {
    return {
      action: "fetch_next",
      nextPhase: "PREPARING",
      pausedFrom: null,
      openAnswerId: null,
      questionSeq: null,
    };
  }

  if (openStillPending !== null) {
    if (hasBufferedAudio && unansweredSeq !== null) {
      return {
        action: "finalize_open_answer",
        nextPhase: "THINKING",
        pausedFrom: null,
        openAnswerId: openStillPending,
        questionSeq: unansweredSeq,
      };
    }
    return {
      action: "discard_open_answer",
      nextPhase: "THINKING",
      pausedFrom: null,
      openAnswerId: openStillPending,
      questionSeq: unansweredSeq,
    };
  }

  return {
    action: "fetch_next",
    nextPhase: "THINKING",
    pausedFrom: null,
    openAnswerId: null,
    questionSeq: unansweredSeq,
  };
}

/** Half duplex: audio chunks are ONLY captured and posted while LISTENING in voice mode. */
export function shouldCaptureAudio(state: InterviewMachineState): boolean {
  return (
    state.phase === "LISTENING" &&
    state.inputMode === "voice" &&
    !state.micDenied &&
    state.openAnswerId !== null &&
    !state.audioClosedForOpenAnswer
  );
}

/** Barge-in monitoring runs ONLY while the interviewer is SPEAKING in voice mode. */
export function shouldListenForBargeIn(state: InterviewMachineState): boolean {
  return state.phase === "SPEAKING" && state.inputMode === "voice" && !state.micDenied;
}

/** Checkpoint snapshot saved to `PUT /sessions/{id}/checkpoint`, or null when nothing to save. */
export function toCheckpoint(state: InterviewMachineState): MachineCheckpoint | null {
  if (!state.sessionId || !CHECKPOINT_PHASES.has(state.phase)) {
    return null;
  }
  return {
    phase: state.phase,
    open_answer_id: state.openAnswerId,
  };
}

export function interviewMachineReducer(
  state: InterviewMachineState,
  action: InterviewMachineAction,
): InterviewMachineState {
  switch (action.type) {
    case "RESET":
      return initialMachineState();

    case "CONNECTION_STATUS":
      if (state.connection === action.status) return state;
      return { ...state, connection: action.status };

    case "SET_ERROR":
      return { ...state, error: action.error };

    case "CLEAR_ERROR":
      return state.error === null ? state : { ...state, error: null };

    case "SET_INPUT_MODE":
      return {
        ...state,
        inputMode: action.mode,
      };

    case "MIC_DENIED":
      return {
        ...state,
        micDenied: true,
        inputMode: "typed",
        error: action.error ?? "Microphone permission was denied. You can type your answers instead.",
      };

    case "PREPARE_START":
      if (state.phase !== "IDLE" && state.phase !== "COMPLETED") return state;
      return {
        ...initialMachineState(),
        inputMode: state.inputMode,
        micDenied: state.micDenied,
        phase: "PREPARING",
      };

    case "PREPARE_FAILED":
      if (state.phase !== "PREPARING") return state;
      return {
        ...state,
        phase: "IDLE",
        error: action.error,
      };

    case "SESSION_STARTED":
      if (state.phase !== "PREPARING" && state.phase !== "RECOVERING") return state;
      return {
        ...state,
        phase: "THINKING",
        sessionId: action.sessionId,
        pausedFrom: null,
        recovery: null,
        error: null,
      };

    case "QUESTION_RECEIVED": {
      if (state.phase !== "THINKING" && state.phase !== "RECOVERING") return state;
      if (action.speak) {
        return {
          ...state,
          phase: "SPEAKING",
          currentQuestionSeq: action.questionSeq,
          openAnswerId: null,
          audioSentForOpenAnswer: false,
          audioClosedForOpenAnswer: false,
          lastUploadedSeq: -1,
          partial: null,
          bargedIn: false,
          recovery: null,
          error: null,
        };
      }
      return {
        ...state,
        phase: "LISTENING",
        currentQuestionSeq: action.questionSeq,
        openAnswerId: action.openAnswerId ?? null,
        audioSentForOpenAnswer: false,
        audioClosedForOpenAnswer: false,
        lastUploadedSeq: -1,
        partial: null,
        bargedIn: false,
        recovery: null,
        error: null,
      };
    }

    case "SPEAK_FINISHED": {
      if (state.phase !== "SPEAKING") return state;
      const keepExisting = state.openAnswerId !== null;
      return {
        ...state,
        phase: "LISTENING",
        openAnswerId: keepExisting ? state.openAnswerId : action.openAnswerId,
        audioSentForOpenAnswer: keepExisting ? state.audioSentForOpenAnswer : false,
        audioClosedForOpenAnswer: keepExisting ? state.audioClosedForOpenAnswer : false,
        lastUploadedSeq: keepExisting ? state.lastUploadedSeq : -1,
        partial: keepExisting ? state.partial : null,
        bargedIn: false,
      };
    }

    case "BARGE_IN": {
      if (state.phase !== "SPEAKING") return state;
      const keepExisting = state.openAnswerId !== null;
      return {
        ...state,
        phase: "LISTENING",
        openAnswerId: keepExisting ? state.openAnswerId : action.openAnswerId,
        audioSentForOpenAnswer: keepExisting ? state.audioSentForOpenAnswer : false,
        audioClosedForOpenAnswer: keepExisting ? state.audioClosedForOpenAnswer : false,
        lastUploadedSeq: keepExisting ? state.lastUploadedSeq : -1,
        partial: keepExisting ? state.partial : null,
        bargedIn: true,
      };
    }

    case "REPLAY_QUESTION": {
      if (state.phase !== "LISTENING" && state.phase !== "SPEAKING") return state;
      return {
        ...state,
        phase: "SPEAKING",
        bargedIn: false,
      };
    }

    case "AUDIO_CHUNK_ACK": {
      if (state.phase !== "LISTENING" && state.phase !== "TRANSCRIBING") return state;
      if (!state.openAnswerId || action.partial.answerId !== state.openAnswerId) return state;
      if (state.audioClosedForOpenAnswer) return state;
      return {
        ...state,
        audioSentForOpenAnswer: true,
        lastUploadedSeq: Math.max(state.lastUploadedSeq, action.partial.seq),
        partial: action.partial,
        connection: "online",
      };
    }

    case "AUDIO_ANSWER_CLOSED": {
      if (!state.openAnswerId || action.answerId !== state.openAnswerId) return state;
      return {
        ...state,
        audioClosedForOpenAnswer: true,
        connection: "online",
      };
    }

    case "DISCARD_ANSWER": {
      if (state.phase !== "LISTENING") return state;
      return {
        ...state,
        openAnswerId: action.nextOpenAnswerId,
        audioSentForOpenAnswer: false,
        audioClosedForOpenAnswer: false,
        lastUploadedSeq: -1,
        partial: null,
        bargedIn: false,
        error: null,
      };
    }

    case "END_OF_ANSWER": {
      if (state.phase !== "LISTENING") return state;
      return {
        ...state,
        phase: "TRANSCRIBING",
        error: null,
      };
    }

    case "ANSWER_FINALIZED": {
      if (state.phase !== "TRANSCRIBING" && state.phase !== "RECOVERING") return state;
      return {
        ...state,
        phase: "THINKING",
        openAnswerId: null,
        audioSentForOpenAnswer: false,
        audioClosedForOpenAnswer: false,
        lastUploadedSeq: -1,
        partial: null,
        bargedIn: false,
        error: null,
      };
    }

    case "FINALIZE_FAILED": {
      if (state.phase !== "TRANSCRIBING") return state;
      return {
        ...state,
        phase: "LISTENING",
        error: action.error,
      };
    }

    case "PAUSE": {
      if (state.phase === "PAUSED") return state;
      if (!PAUSABLE_PHASES.has(state.phase)) return state;
      // Pause revokes the open answer buffer on the server; drop it immediately
      // so the upload queue aborts and resume always allocates a fresh id.
      return {
        ...state,
        phase: "PAUSED",
        pausedFrom: state.phase,
        openAnswerId: null,
        audioSentForOpenAnswer: false,
        audioClosedForOpenAnswer: false,
        lastUploadedSeq: -1,
        partial: null,
        bargedIn: false,
      };
    }

    case "RESUME": {
      if (state.phase !== "PAUSED") return state;
      const from = state.pausedFrom && PAUSABLE_PHASES.has(state.pausedFrom)
        ? state.pausedFrom
        : "THINKING";
      const target = from === "TRANSCRIBING" ? "THINKING" : from;
      return {
        ...state,
        phase: target,
        pausedFrom: null,
        openAnswerId: target === "LISTENING" ? (action.openAnswerId ?? null) : null,
        audioSentForOpenAnswer: false,
        audioClosedForOpenAnswer: false,
        lastUploadedSeq: -1,
        partial: null,
        bargedIn: false,
        error: null,
      };
    }

    case "RECOVERY_START":
      return {
        ...initialMachineState(),
        inputMode: state.inputMode,
        micDenied: state.micDenied,
        phase: "RECOVERING",
        sessionId: action.sessionId,
      };

    case "RECOVERY_LOADED": {
      if (state.phase !== "RECOVERING") return state;
      const plan = planRecovery(action.session, action.hasBufferedAudio);
      return {
        ...state,
        sessionId: action.session.id,
        currentQuestionSeq: plan.questionSeq,
        openAnswerId: plan.openAnswerId,
        audioSentForOpenAnswer:
          plan.openAnswerId !== null && action.hasBufferedAudio,
        pausedFrom: plan.pausedFrom,
        recovery: plan,
        error: null,
      };
    }

    case "RECOVERY_COMPLETE": {
      if (state.phase !== "RECOVERING") return state;
      const isPaused = action.nextPhase === "PAUSED";
      return {
        ...state,
        phase: action.nextPhase,
        currentQuestionSeq:
          action.currentQuestionSeq !== undefined
            ? action.currentQuestionSeq
            : state.currentQuestionSeq,
        openAnswerId: isPaused
          ? null
          : action.openAnswerId !== undefined
            ? action.openAnswerId
            : null,
        audioSentForOpenAnswer: isPaused ? false : (action.audioSentForOpenAnswer ?? false),
        audioClosedForOpenAnswer: false,
        lastUploadedSeq: -1,
        partial: null,
        pausedFrom:
          action.pausedFrom !== undefined ? action.pausedFrom : state.pausedFrom,
        recovery: null,
        error: null,
      };
    }

    case "RECOVERY_FAILED":
      if (state.phase !== "RECOVERING") return state;
      return {
        ...initialMachineState(),
        inputMode: state.inputMode,
        micDenied: state.micDenied,
        phase: "IDLE",
        error: action.error,
      };

    case "COMPLETE":
      if (state.phase === "IDLE") return state;
      return {
        ...state,
        phase: "COMPLETED",
        pausedFrom: null,
        openAnswerId: null,
        audioSentForOpenAnswer: false,
        audioClosedForOpenAnswer: false,
        lastUploadedSeq: -1,
        partial: null,
        bargedIn: false,
        recovery: null,
      };

    default:
      return state;
  }
}
