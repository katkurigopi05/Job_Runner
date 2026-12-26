import assert from "node:assert/strict";
import { test } from "node:test";
import { LAST_SEEN_NOTE_DAYS, lastSeenNote } from "../src/lib/last-seen.ts";

const now = new Date("2026-12-23T20:00:00Z");
const seen = (days, closed = false) =>
  lastSeenNote({ last_seen_at: new Date(now.getTime() - days * 86_400_000).toISOString(), closed }, now);

test("an open job is noted from 14 days unseen, and not before", () => {
  assert.equal(LAST_SEEN_NOTE_DAYS, 14);
  assert.equal(seen(13.9), null);
  assert.equal(seen(14), "Last seen on the job board 14 days ago. It may be closed.");
  assert.equal(seen(23), "Last seen on the job board 23 days ago. It may be closed.");
});

test("a closed job, or one no board was read for, has no note", () => {
  assert.equal(seen(40, true), null);
  assert.equal(lastSeenNote({ last_seen_at: null, closed: false }, now), null);
});
