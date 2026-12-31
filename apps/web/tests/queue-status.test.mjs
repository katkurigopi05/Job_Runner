import assert from "node:assert/strict";
import test from "node:test";

import { badgeOf, currentApplication, refreshEvery } from "../src/lib/queue-status.ts";

const URL = "https://boards.example.com/jobs/1";
const row = (status, extra = {}) => ({ id: "a", url: URL, status, ...extra });

test("the label follows the list, not the row this page made", () => {
  const justQueued = row("queued");
  assert.equal(currentApplication([row("running")], justQueued, URL).status, "running");
  assert.equal(currentApplication([], justQueued, URL).status, "queued");
  assert.equal(currentApplication(undefined, null, URL), null);
  assert.equal(currentApplication([row("running", { url: "https://other", id: "b" })], null, URL), null);
});

test("a captcha says to finish by hand and leads there", () => {
  const badge = badgeOf(row("failed", { failure_reason: "manual_completion_required" }));
  assert.deepEqual(badge, { label: "Finish by hand", href: "/finish", variant: "attn" });
  assert.equal(badgeOf(row("failed", { failure_reason: "site_error" })).label, "Failed");
});

test("being written and ready for review each say so", () => {
  assert.equal(badgeOf(row("running")).label, "Tailoring…");
  assert.equal(badgeOf(row("needs_review")).href, "/review");
  assert.equal(badgeOf(row("something_new")).label, "something_new");
});

test("the list is asked again only while something is moving", () => {
  assert.equal(refreshEvery([row("queued")]), 3_000);
  assert.equal(refreshEvery([row("running")]), 3_000);
  assert.equal(refreshEvery([row("failed"), row("submitted")]), false);
  assert.equal(refreshEvery(undefined), false);
});
