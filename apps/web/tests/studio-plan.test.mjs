import assert from "node:assert/strict";
import { test } from "node:test";
import { needName, planConcerns, planNotes, whereItIs } from "../src/lib/studio-plan.ts";

const source = (kind, ref) => ({ kind, ref, excerpt: "x" });
const need = (...sources) => ({ term: "Kafka", required: true, status: "covered", sources, or_any: [] });

test("a need names each place once", () => {
  assert.equal(whereItIs(need(source("resume_entry", "projects:1"))), "you have this in Projects");
  assert.equal(
    whereItIs(need(source("resume_entry", "experience:1"), source("resume_entry", "experience:2"), source("shared_section", "skills"))),
    "you have this in Experience and Skills",
  );
});

test("a repository is named as one, never as a section of the résumé", () => {
  assert.equal(whereItIs(need(source("project_metadata", "alpha"))), "you have this in the GitHub project alpha");
});

test("a need with no source is not in the résumé", () => {
  assert.equal(whereItIs(need()), "not in your résumé");
});

test("a gap a need already shows is not said twice", () => {
  const plan = { top_needs: [need(), need(source("shared_section", "skills"))], lead_with: [], gaps: ["Kafka", "Terraform"], unknowns: ["Go"] };
  assert.deepEqual(planNotes(plan), ["Terraform", "Go"]);
});

test("a need with choices names them all, and says which one is there", () => {
  const choice = { ...need(source("shared_section", "skills")), term: "Python", or_any: ["Go", "Rust"] };
  assert.equal(needName(choice), "Python, Go or Rust");
  assert.equal(whereItIs(choice), "you have Python in Skills");
  assert.equal(needName(need()), "Kafka");
});

test("at most three concerns are shown, in order", () => {
  assert.deepEqual(planConcerns({ concerns: ["a", "b", "c", "d"] }), ["a", "b", "c"]);
  assert.deepEqual(planConcerns({ concerns: [] }), []);
});
