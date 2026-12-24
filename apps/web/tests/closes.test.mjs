import assert from "node:assert/strict";
import { test } from "node:test";
import { closesText } from "../src/app/matches/closes.ts";

const now = new Date("2026-12-23T20:00:00Z");

test("a closing date is a day, a countdown within a week, or passed", () => {
  assert.equal(closesText("2027-01-14", now), "Closes 14 Jan");
  assert.equal(closesText("2026-12-31", now), "Closes 31 Dec");
  assert.equal(closesText("2026-12-30", now), "Closes in 7 days");
  assert.equal(closesText("2026-12-26", now), "Closes in 3 days");
  assert.equal(closesText("2026-12-24", now), "Closes in 1 day");
  assert.equal(closesText("2026-12-23", now), "Closes today");
  assert.equal(closesText("2026-12-21", now), "Closing date passed 21 Dec");
});

test("days are counted in the owner's time zone, not UTC", () => {
  // 06:00 UTC on the 24th is still the evening of the 23rd in California.
  assert.equal(closesText("2026-12-23", new Date("2026-12-24T06:00:00Z")), "Closes today");
});

test("a date most of a year away names its year", () => {
  assert.equal(closesText("2026-02-01", now), "Closing date passed 1 Feb 2026");
});
