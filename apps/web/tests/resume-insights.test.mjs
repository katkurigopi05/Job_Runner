// What holds approval, which findings can be acknowledged, and which diff line
// an explanation belongs to (`src/lib/resume-insights.ts`).
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  approvalHold,
  canAcknowledge,
  explanationFor,
  isHolding,
  sourceLabel,
  unverifiedIn,
  comparedLines,
} from "../src/lib/resume-insights.ts";

const finding = (overrides = {}) => ({
  id: "finding", kind: "fact_changed", severity: "blocking", origin: "rewrite",
  refs: ["experience:0"], message: "A fact differs.", acknowledged_at: null, ...overrides,
});
const insights = (contradictions, explanations = []) => ({ contradictions, explanations });

describe("approvalHold", () => {
  test("holds nothing without insights, findings or a blocking one", () => {
    assert.equal(approvalHold(null), null);
    assert.equal(approvalHold(insights([])), null);
    assert.equal(
      approvalHold(insights([finding({ severity: "warning" }), finding({ severity: "info" })])),
      null,
    );
  });

  test("holds until every blocking finding is acknowledged", () => {
    const acknowledged = finding({ acknowledged_at: "2026-01-15T12:00:00Z" });
    assert.match(approvalHold(insights([acknowledged, finding()])), /1 blocking finding must/);
    assert.match(approvalHold(insights([finding(), finding()])), /2 blocking findings must/);
    assert.equal(approvalHold(insights([acknowledged])), null);
  });

  test("names a profile mismatch as something to fix, apart from the rest", () => {
    const mismatch = finding({ kind: "profile_mismatch" });
    const alone = approvalHold(insights([mismatch]));
    assert.match(alone, /1 profile mismatch must be fixed\./);
    assert.doesNotMatch(alone, /acknowledged/);
    assert.match(
      approvalHold(insights([mismatch, mismatch, finding()])),
      /2 profile mismatches must be fixed, and 1 blocking finding must be fixed or acknowledged/,
    );
  });
});

describe("canAcknowledge", () => {
  test("only a blocking finding that is not a profile mismatch", () => {
    assert.equal(canAcknowledge(finding()), true);
    assert.equal(canAcknowledge(finding({ severity: "warning" })), false);
    assert.equal(canAcknowledge(finding({ acknowledged_at: "2026-01-15T12:00:00Z" })), false);
    const mismatch = finding({ kind: "profile_mismatch" });
    assert.equal(canAcknowledge(mismatch), false);
    assert.equal(isHolding(mismatch), true);
  });
});

describe("explanationFor", () => {
  const line = { line_id: "experience:1", before: "Built it.", after: "Built it well." };

  test("matches a line on both its texts", () => {
    const found = explanationFor(insights([], [line]), { original: "Built it.", tailored: "Built it well." });
    assert.equal(found, line);
  });

  test("returns null rather than a near match", () => {
    assert.equal(explanationFor(insights([], [line]), { original: "Built it.", tailored: "Other." }), null);
    assert.equal(explanationFor(null, { original: "Built it.", tailored: "Built it well." }), null);
  });
});

test("sourceLabel names the kind of source and where it is", () => {
  assert.equal(
    sourceLabel({ kind: "repo_evidence", ref: "tools/go.mod:3", excerpt: "x" }),
    "Repository file: tools/go.mod:3",
  );
});

describe("unverified lines", () => {
  const change = { original: "Built services.", tailored: "Built Kafka services." };
  const explained = (...terms) => insights([], [{ before: change.original, after: change.tailored, terms }]);
  const kafka = { term: "Kafka", status: "unverified", message: "names Kafka" };
  const python = { term: "Python", status: "backed", message: null };

  test("a line's own record is used first, then its explanation", () => {
    assert.deepEqual(unverifiedIn(null, { ...change, unverified: ["recorded"] }), ["recorded"]);
    assert.deepEqual(unverifiedIn(explained(python, kafka), { ...change, unverified: [] }), ["names Kafka"]);
    assert.deepEqual(unverifiedIn(explained(python), change), []);
    assert.deepEqual(unverifiedIn(null, change), []);
  });

  test("a résumé with no diff of its own lists every changed line beside the original", () => {
    const line = { before: change.original, line: change.tailored };
    assert.deepEqual(comparedLines(explained(python, kafka)), [{ ...line, reasons: ["names Kafka"] }]);
    assert.deepEqual(comparedLines(explained(python)), [{ ...line, reasons: [] }]);
    assert.deepEqual(comparedLines(null), []);
  });
});
