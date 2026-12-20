import assert from "node:assert/strict";
import { test } from "node:test";
import { EVIDENCE_OPTIONS, matchFeedQuery, updateMatchFilter } from "../src/app/matches/filter-query.ts";

const chosen = { work_arrangement: "hybrid", employment_type: "contract", source: "rippling" };

test("all three controls preserve the other selections and clear by removing their key", () => {
  let params = new URLSearchParams({ remote: "false" });
  assert.deepEqual(Object.keys(EVIDENCE_OPTIONS), Object.keys(chosen));
  for (const [key, value] of Object.entries(chosen)) {
    assert.ok(value in EVIDENCE_OPTIONS[key]);
    params = updateMatchFilter(params, key, value);
  }
  assert.deepEqual(Object.fromEntries(params), { remote: "false", ...chosen });

  for (const key of Object.keys(chosen)) {
    const cleared = updateMatchFilter(params, key, "");
    assert.equal(cleared.has(key), false);
    assert.equal(cleared.size, 3);
    for (const sibling of Object.keys(chosen).filter((other) => other !== key)) {
      assert.equal(cleared.get(sibling), chosen[sibling]);
    }
  }
});

test("reloaded and restored search params are forwarded to the server feed", () => {
  const url = new URL("https://example.com/matches");
  url.search = new URLSearchParams(chosen).toString();
  const savedFilters = Object.fromEntries(url.searchParams);
  const restored = new URLSearchParams(savedFilters);
  for (const search of [url.searchParams, restored]) {
    assert.deepEqual(Object.fromEntries(matchFeedQuery(Object.fromEntries(search))), {
      include_applied: "false",
      ...chosen,
    });
  }
  assert.deepEqual(Object.fromEntries(matchFeedQuery({})), { include_applied: "false" });
});
