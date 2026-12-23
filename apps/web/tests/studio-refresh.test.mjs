import assert from "node:assert/strict";
import { test } from "node:test";
import {
  destinations,
  evidenceLine,
  isEmptyCheck,
  requestKey,
  saveDestinations,
  savedAge,
  savedRequest,
  verdictOn,
  wantsLive,
} from "../src/lib/studio-refresh.ts";

const body = {
  candidate_id: "c", profile_id: null, base_resume_id: null, job_description: "Python",
  role_track: "swe", selected_project_ids: ["a"], selected_certification_ids: null,
  include_internships: true, use_model: true, live_projects: true, live_code: false,
  model_provider: "kaggle", replace_source_projects: true,
};
const arrival = { askedAt: 1, choicesNow: 1, hasDraft: true, hasOwnerWork: false, isEmptyCheck: false };

test("the saved request turns every live option off and keeps the rest", () => {
  const saved = savedRequest(body);
  assert.equal(wantsLive(body), true);
  assert.equal(wantsLive(saved), false);
  assert.deepEqual({ ...saved, use_model: true, live_projects: true }, body);
  assert.equal(body.use_model, true, "the request it was given is unchanged");
});

const editorial = { editorial: true, writing_sample: "Short.", locked_sections: ["projects"] };

test("the saved request says nothing about editorial mode", () => {
  assert.equal(wantsLive({ ...savedRequest(body), editorial: true }), true);
  assert.deepEqual(savedRequest({ ...body, ...editorial }), savedRequest(body));
});

test("editorial mode says what it sends, and a locked Projects section is not in it", () => {
  const alone = destinations({ ...savedRequest(body), ...editorial, model_provider: "kaggle" });
  assert.deepEqual(alone.map((d) => d.to), ["Your Kaggle GPU"]);
  assert.match(alone[0].what, /^Up to 8 résumé bullets.*writing sample/);
  assert.doesNotMatch(alone[0].what, /job description/);
  assert.doesNotMatch(destinations({ ...savedRequest(body), editorial: true })[0].what, /sample/);
  const both = destinations({ ...savedRequest(body), ...editorial, use_model: true });
  assert.match(both[0].what, /gain a term.*Up to 8/);
  assert.doesNotMatch(both[0].what, /descriptions/);
});

test("each live option alone counts as live", () => {
  for (const option of ["use_model", "live_projects", "live_code"]) {
    assert.equal(wantsLive({ ...savedRequest(body), [option]: true }), true, option);
  }
});

test("every choice is part of the request key", () => {
  for (const change of [{ job_description: "Go" }, { selected_project_ids: ["b"] }, { use_model: false }]) {
    assert.notEqual(requestKey({ ...body, ...change }), requestKey(body));
  }
});

test("an answer asked for before a change is dropped, even with no draft", () => {
  assert.equal(verdictOn({ ...arrival, choicesNow: 2, hasDraft: false }), "drop");
  // Changed away and back: the choices read the same, but two changes were made.
  assert.equal(verdictOn({ ...arrival, choicesNow: 3 }), "drop");
});

test("an answer never replaces the owner's work or a useful draft by itself", () => {
  assert.equal(verdictOn(arrival), "apply");
  assert.equal(verdictOn({ ...arrival, hasOwnerWork: true }), "offer");
  assert.equal(verdictOn({ ...arrival, isEmptyCheck: true }), "offer");
  assert.equal(verdictOn({ ...arrival, isEmptyCheck: true, hasDraft: false }), "apply");
});

test("only a whole check reads as checked", () => {
  assert.match(evidenceLine({ evidence_state: "checked" }, null), /^Checked live/);
  for (const state of ["saved", "partial", "unchecked", undefined]) {
    assert.doesNotMatch(evidenceLine({ evidence_state: state }, null), /^Checked live/);
  }
  assert.match(evidenceLine({ evidence_state: "saved" }, "3 days ago"), /synced 3 days ago/);
  assert.match(evidenceLine({ evidence_state: null, code_review: { findings: [] } }, null), /findings and limits/);
});

test("a check that read no repository or found no code is empty", () => {
  assert.equal(isEmptyCheck({ evidence_state: "unchecked" }), true);
  assert.equal(isEmptyCheck({ evidence_state: null, code_review: { findings: [] } }), true);
  assert.equal(isEmptyCheck({ evidence_state: null, code_review: { findings: [{}] } }), false);
  assert.equal(isEmptyCheck({ evidence_state: "partial" }), false);
});

test("the age is plain words, and missing when the time is", () => {
  const now = Date.parse("2026-12-22T12:00:00Z");
  assert.equal(savedAge("2026-12-22T11:30:00Z", now), "less than an hour ago");
  assert.equal(savedAge("2026-12-22T11:00:00Z", now), "1 hour ago");
  assert.equal(savedAge("2026-12-19T12:00:00Z", now), "3 days ago");
  assert.equal(savedAge("2026-12-23T12:00:00Z", now), "less than an hour ago");
  assert.equal(savedAge(null, now), null);
  assert.equal(savedAge("not a date", now), null);
});

test("every destination is named with what goes to it", () => {
  assert.deepEqual(destinations(savedRequest(body)), []);
  const [github, kaggle] = destinations(body);
  assert.match(github.to, /GitHub/);
  assert.match(kaggle.to, /Kaggle/);
  assert.match(kaggle.what, /bullets.*job description.*descriptions.*public and not forks/);
  const configured = destinations({ ...body, live_projects: false, model_provider: "configured" });
  assert.match(configured[0].to, /may be a cloud service/);
  const code = destinations({ ...body, live_code: true });
  assert.match(code[0].what, /private ones too/);
  assert.doesNotMatch(code[1].what, /descriptions/);
});

test("a save names GitHub only when the draft being saved is checked there again", () => {
  const live = { ...body, use_model: false };
  const [github, ...rest] = saveDestinations(live, { projects: 1, approvals: 0 });
  assert.match(github.to, /GitHub/);
  assert.match(github.what, /projects in this draft/);
  assert.deepEqual(rest, [], "a save never asks a model");
  assert.deepEqual(saveDestinations(live, { projects: 0, approvals: 0 }), []);
  assert.deepEqual(saveDestinations(savedRequest(body), { projects: 1, approvals: 0 }), []);

  const code = { ...body, live_projects: false, live_code: true };
  assert.match(saveDestinations(code, { projects: 1, approvals: 1 })[0].what, /private ones too/);
  assert.deepEqual(saveDestinations(code, { projects: 1, approvals: 0 }), []);
});
