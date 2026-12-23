import assert from "node:assert/strict";
import { test } from "node:test";
import { leadAge } from "../src/app/matches/lead-age.ts";
import { matchFeedQuery } from "../src/app/matches/filter-query.ts";

const now = new Date("2026-12-22T12:00:00Z");
const lead = { published_at: null, first_seen_at: "2026-12-21T11:00:00Z" };

test("a lead's age is its posting date, or when it was first seen", () => {
  assert.equal(leadAge({ ...lead, published_at: "2026-12-18T00:00:00Z" }, now), "posted 4 days ago");
  assert.equal(leadAge({ ...lead, published_at: "2026-12-22T09:00:00Z" }, now), "posted today");
  assert.equal(leadAge(lead, now), "first seen 1 day ago, no posting date");
});

test("leads are asked for only when the filter is on", () => {
  assert.equal(matchFeedQuery({}).has("leads"), false);
  assert.equal(matchFeedQuery({ leads: "true" }).get("leads"), "true");
});
