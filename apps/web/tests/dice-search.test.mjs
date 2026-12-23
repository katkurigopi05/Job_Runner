import assert from "node:assert/strict";
import { test } from "node:test";
import { diceImportRequest } from "../src/app/matches/dice-import-request.ts";
import { EVIDENCE_OPTIONS, matchFeedQuery } from "../src/app/matches/filter-query.ts";

const query = { keyword: "data engineer", location: "San Jose", workplace: "Hybrid" };
const page = { result_set_id: "opaque-token", page: 3 };

test("Dice selection imports carry the cache token and selected IDs only", () => {
  assert.deepEqual(diceImportRequest("selection", query, page, ["a", "b"]), {
    mode: "selection",
    result_set_id: "opaque-token",
    dice_ids: ["a", "b"],
  });
});

test("Dice page imports carry the submitted filters and explicit page", () => {
  assert.deepEqual(diceImportRequest("search", query, page, ["a"]), {
    mode: "search",
    search: { ...query, page: 3 },
  });
});

test("the match feed picker forwards Dice as a source", () => {
  assert.equal(EVIDENCE_OPTIONS.source.dice, "Dice");
  assert.equal(matchFeedQuery({ source: "dice", work_arrangement: "remote" }).get("source"), "dice");
});
