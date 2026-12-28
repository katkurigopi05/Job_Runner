import assert from "node:assert/strict";
import { test } from "node:test";
import { resumePractice } from "../src/lib/anyjob-resume.ts";

const opening = {
  seq: 0, text: "Tell me about your work.", move: "open", because: "Start with experience.",
  skill_id: null, step: null,
};
const answer = { seq: 1, revision: 4, text: "I led a migration." };
const reply = {
  seq: 1, text: "How did you test it?", move: "probe", because: "Ask for evidence.",
  skill_id: "testing", step: "try",
};
const practice = {
  turns: [opening, answer, reply],
  revision: 4,
  opening_revision: 1,
  pending_reply: null,
  is_finished: false,
};

test("restores ordered exchanges and waits at the next sequence", () => {
  const resumed = resumePractice(practice);
  assert.deepEqual(resumed.exchanges.map(({ revision, answer, reply, step, skillId }) =>
    [revision, answer, reply, step, skillId]), [
    [1, "", opening.text, null, null],
    [4, answer.text, reply.text, "try", "testing"],
  ]);
  assert.equal(resumed.seq, 2);
  assert.equal(resumed.revision, 5);
  assert.equal(resumed.ask, null);
  assert.equal(resumed.isFinished, false);
});

test("asks for an interrupted reply at the same sequence with a fresh revision", () => {
  const resumed = resumePractice({
    ...practice, turns: [opening], revision: 4,
    pending_reply: { text: answer.text, partial: { ...reply, text: "How did" } },
  });
  assert.deepEqual(resumed.ask, { seq: 1, revision: 5, text: answer.text, resume_revision: 4 });
  assert.equal(resumed.exchanges[1].reply, "How did");
  assert.equal(resumed.exchanges[1].revision, 5);
  assert.equal(resumed.exchanges[1].isCut, true);
});

test("a fresh practice asks for the opening and a finished practice asks for no reply", () => {
  const fresh = { ...practice, turns: [], revision: -1 };
  assert.deepEqual(resumePractice(fresh).ask, { seq: 0, revision: 0, text: "" });
  assert.equal(resumePractice({ ...fresh, is_finished: true }).ask, null);
  assert.equal(resumePractice({ ...practice, is_finished: true }).isFinished, true);
});

test("restoring a completed closing turn leaves the practice ready for results", () => {
  const closed = resumePractice({ ...practice, turns: [opening, answer, { ...reply, move: "close" }] });
  assert.equal(closed.isFinished, true);
  assert.equal(closed.ask, null);
});
