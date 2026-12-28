import type { InterviewerTurn, ReplyAsk, ResumeSession } from "./anyjob-api.ts";
import type { Exchange } from "./anyjob-talk.ts";

function exchange(turn: InterviewerTurn, revision: number, answer: string, isCut: boolean): Exchange {
  return {
    revision, answer, reply: turn.text, because: turn.because, step: turn.step,
    skillId: turn.skill_id, responseMs: null, isAudible: false, isTyped: false, isCut,
  };
}

export function resumePractice(session: ResumeSession) {
  const exchanges: Exchange[] = [];
  let answer = null;
  let lastReply: InterviewerTurn | undefined;
  for (const turn of session.turns) {
    if ("revision" in turn) {
      answer = turn;
    } else {
      exchanges.push(exchange(turn, answer?.revision ?? session.opening_revision, answer?.text ?? "", false));
      lastReply = turn;
      answer = null;
    }
  }
  const seq = (lastReply?.seq ?? -1) + 1;
  const revision = session.revision + 1;
  const isFinished = session.is_finished || (lastReply?.move === "close" && !session.pending_reply);
  let ask: ReplyAsk | null = null;
  if (!isFinished) {
    if (session.pending_reply) {
      const { text, partial } = session.pending_reply;
      ask = { seq, revision, text, resume_revision: session.revision };
      if (partial) exchanges.push(exchange(partial, revision, text, true));
    } else if (seq === 0) {
      ask = { seq, revision, text: "" };
    }
  }
  return { exchanges, seq, revision, isFinished, ask };
}
