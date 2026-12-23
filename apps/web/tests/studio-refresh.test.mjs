import assert from "node:assert/strict";
import { test } from "node:test";
import {
  destinations,
  evidenceLine,
  isEmptyCheck,
  requestKey,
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
const arrival = { askedKey: "k", currentKey: "k", hasDraft: true, hasOwnerWork: false, isEmptyCheck: false };

test("the saved request turns every live option off and keeps the rest", () => {
  const saved = savedRequest(body);
  assert.equal(wantsLive(body), true);
  assert.equal(wantsLive(saved), false);
  assert.deepEqual({ ...saved, use_model: true, live_projects: true }, body);
  assert.equal(body.use_model, true, "the request it was given is unchanged");
});

test("each live option alone counts as live", () => {
  for (const option of ["use_model", "live_projects", "live_code"]) {
    assert.equal(wantsLive({ ...savedRequest(body), [option]: true }), true, option);
  }
});

test("an answer for an older job or older choices is dropped, even with no draft", () => {
  const changes = [{ job_description: "Go" }, { selected_project_ids: ["b"] }, { use_model: false }];
  for (const change of changes) {
    const currentKey = requestKey({ ...body, ...change });
    assert.equal(
      verdictOn({ ...arrival, askedKey: requestKey(body), currentKey, hasDraft: false }),
      "drop",
    );
  }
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
