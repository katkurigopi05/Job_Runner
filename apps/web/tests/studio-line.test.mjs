import assert from "node:assert/strict";
import { test } from "node:test";
import {
  answersLine, editsToSave, goesTo, isMissingNote, lineIn, lineRequest, undoOf, wentTo, withEdit, withoutEdit,
} from "../src/lib/studio-line.ts";

const LINE = "Built a scanner in Python.";
const BETTER = "Wrote a scanner in Python.";
const row = { text: LINE, origin: "resume", label: "", original: null, line_id: "experience:1" };
const edit = { line_id: "experience:1", original: LINE, tailored: BETTER, answered_by: "ollama" };
const lines = { experience: [row], projects: [{ ...row, line_id: "projects:4" }] };

test("the panel names the model that will be asked, and what stays here", () => {
  assert.match(goesTo("kaggle"), /your Kaggle GPU/);
  assert.match(goesTo("configured"), /may be a cloud service/);
  for (const choice of ["kaggle", "configured"]) assert.match(goesTo(choice), /job description.*not sent/);
});

test("where the line went names every provider in order, or none", () => {
  assert.equal(wentTo([]), "This line was not sent to any model.");
  assert.equal(wentTo(["ollama"]), "This line was sent to ollama.");
  assert.equal(wentTo(["gemini", "ollama"]), "This line was sent to gemini, then ollama.");
});

test("a line is looked up in its own section", () => {
  assert.equal(lineIn(lines, [], "projects", LINE).line_id, "projects:4");
  assert.equal(lineIn(lines, [], "projects", "Typed by hand."), null);
});

test("an accepted line reads as a rewrite that can be changed again or restored", () => {
  const found = lineIn(lines, [edit], "experience", BETTER);
  assert.deepEqual([found.origin, found.original, found.line_id], ["rewrite", LINE, "experience:1"]);
  assert.equal(lineIn(lines, [edit], "projects", BETTER), null);
  const rewritten = { experience: [{ ...row, text: BETTER, origin: "rewrite", original: LINE }] };
  const restored = lineIn(rewritten, [], "experience", LINE);
  assert.deepEqual([restored.origin, restored.original, restored.line_id], ["resume", null, "experience:1"]);
});

test("a second change to a line replaces the first, and only what is in the draft is saved", () => {
  const again = { ...edit, tailored: "Made a scanner in Python." };
  const edits = withEdit([edit], again, BETTER);
  assert.deepEqual(edits.map((item) => item.tailored), [again.tailored]);
  assert.deepEqual(editsToSave(edits, { experience: [again.tailored] }), [
    { line_id: "experience:1", original: LINE, tailored: again.tailored },
  ]);
  assert.deepEqual(editsToSave(edits, { experience: [LINE] }), []);
  assert.deepEqual(editsToSave(edits, { projects: [again.tailored] }), []);
});

test("an answer for another line, or for other wording, is not this line's", () => {
  const proposal = { line_id: "experience:1", current: LINE };
  assert.equal(answersLine(proposal, row), true);
  assert.equal(answersLine(proposal, { ...row, text: BETTER }), false);
  assert.equal(answersLine(proposal, { ...row, line_id: "projects:4" }), false);
});

test("the request carries the draft's own choices and the wording it replaced", () => {
  const draft = {
    candidate_id: "c", profile_id: "p", base_resume_id: null, job_description: "Python",
    selected_certification_ids: ["k"], include_internships: false, live_code: true, model_provider: "kaggle",
  };
  const body = lineRequest(draft, "base", "configured", { ...row, text: BETTER, original: LINE }, {
    action: "shorter", instruction: " trim it ",
  });
  assert.deepEqual(body, {
    candidate_id: "c", profile_id: "p", base_resume_id: "base", job_description: "Python",
    selected_certification_ids: ["k"], include_internships: false, live_code: true, model_provider: "configured",
    ask: { line_id: "experience:1", current: BETTER, action: "shorter", instruction: "trim it" },
    rewrite: { original: LINE, tailored: BETTER },
  });
  assert.equal(lineRequest(draft, "base", "kaggle", row, { action: "clearer", instruction: "" }).rewrite, null);
});

test("only the two actions that read the note need one", () => {
  assert.deepEqual(["clearer", "shorter", "stronger", "add_term", "custom"].map((a) => isMissingNote(a, " ")),
    [false, false, false, true, true]);
  assert.equal(isMissingNote("custom", "x"), false);
});

test("undo goes back one change at a time, to the line as it was before each", () => {
  const first = withEdit([], edit, LINE);
  assert.deepEqual(undoOf(first, "experience", BETTER)?.before, { text: LINE, edit: null });
  const again = { ...edit, tailored: "Made a scanner in Python." };
  const second = withEdit(first, again, BETTER);
  const step = undoOf(second, "experience", again.tailored);
  assert.equal(step.before.text, BETTER);
  const back = withoutEdit(second, step);
  assert.deepEqual(back, first);
  assert.deepEqual(withoutEdit(back, undoOf(back, "experience", BETTER)), []);
});

test("a line the draft itself rewrote goes back to that rewrite, not to the original", () => {
  const [taken] = withEdit([], { ...edit, tailored: "Made a scanner in Python." }, BETTER);
  assert.deepEqual(taken.before, { text: BETTER, edit: null });
});

test("a change put aside is not what a later one goes back to, and undo stays in its section", () => {
  const [later] = withEdit(withEdit([], edit, LINE), { ...edit, tailored: "Made a scanner in Python." }, LINE);
  assert.deepEqual(later.before, { text: LINE, edit: null });
  const edits = withEdit([], edit, LINE);
  assert.equal(undoOf(edits, "projects", BETTER), null);
  assert.equal(undoOf(edits, "experience", LINE), null);
});
