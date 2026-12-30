import assert from "node:assert/strict";
import test from "node:test";
import { dayText, jobName, memoryApi, standingLabel } from "../src/lib/anyjob-memory.ts";

test("a day is the same day whatever the time zone", () => {
  assert.equal(dayText("2026-12-31"), "31 December");
  assert.equal(dayText("2027-01-01"), "1 January");
});

test("help is never described as doing it alone", () => {
  assert.deepEqual(["alone", "helped", "partly", "not_yet", null].map(standingLabel), [
    "Shown without help", "Shown with help", "Partly shown", "Not shown yet", "Not practised yet",
  ]);
});

test("a job is named by what is known of it", () => {
  assert.equal(jobName({ title: "Cook", level: "", employer: "North Hotel" }), "Cook, North Hotel");
});

test("each change goes to its own address, and an empty day takes the date away", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ id: "1" }));
  await memoryApi.start("a/b");
  await memoryApi.setInterviewDate("a/b", "2027-01-05");
  await memoryApi.setInterviewDate("a/b", "");
  await memoryApi.forgetJob("a/b");
  await memoryApi.deletePractice("c/d");
  const root = "/api/interview/any-job/memory";
  assert.deepEqual(fetch.mock.calls.map(({ arguments: [url, init] }) => [url, init.method, init.body]), [
    [`${root}/daily`, "POST", '{"job_key":"a/b"}'],
    [`${root}/jobs/a%2Fb/interview-date`, "PUT", '{"on":"2027-01-05"}'],
    [`${root}/jobs/a%2Fb/interview-date`, "PUT", '{"on":null}'],
    [`${root}/jobs/a%2Fb`, "DELETE", undefined],
    [`${root}/practices/c%2Fd`, "DELETE", undefined],
  ]);
});
