import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { registerHooks, stripTypeScriptTypes } from "node:module";

const apiModule = new URL("../src/lib/api.ts", import.meta.url);
const hook = registerHooks({
  load(url, context, nextLoad) {
    if (url !== apiModule.href) return nextLoad(url, context);
    return {
      format: "module",
      shortCircuit: true,
      source: stripTypeScriptTypes(readFileSync(apiModule, "utf8"), { mode: "transform" }),
    };
  },
});
const { request } = await import(apiModule.href);
hook.deregister();

function fakeFetch(t) {
  Object.defineProperty(globalThis, "window", { configurable: true, value: {} });
  t.after(() => { delete globalThis.window; });
  const attempts = [];
  t.mock.method(globalThis, "fetch", (url, init) => {
    const { promise, resolve } = Promise.withResolvers();
    attempts.push({ url, init, resolve });
    return promise;
  });
  return attempts;
}

test("overlapping GETs use one fetch and a settled value is fetched again", async (t) => {
  const attempts = fakeFetch(t);
  const first = request("/fictional");
  const second = request("/fictional", {method: "GET"});
  assert.equal(attempts.length, 1);
  attempts[0].resolve(Response.json({value: 1}));
  assert.deepEqual(await Promise.all([first, second]), [{value: 1}, {value: 1}]);

  const fresh = request("/fictional");
  assert.equal(attempts.length, 2);
  attempts[1].resolve(Response.json({value: 2}));
  assert.deepEqual(await fresh, {value: 2});
});

test("a caller can cancel without cancelling another caller's fetch", async (t) => {
  const attempts = fakeFetch(t);
  const controller = new AbortController();
  const original = request("/fictional", {signal: controller.signal});
  const other = request("/fictional");
  controller.abort();
  assert.equal(attempts.length, 1);
  await assert.rejects(original);
  assert.equal(attempts[0].init.signal.aborted, false);
  attempts[0].resolve(Response.json({value: 1}));
  assert.deepEqual(await other, {value: 1});
});

test("a request with no remaining callers is aborted and can be restarted", async (t) => {
  const attempts = fakeFetch(t);
  const first = new AbortController();
  const second = new AbortController();
  const abandoned = Promise.allSettled([
    request("/fictional", {signal: first.signal}),
    request("/fictional", {signal: second.signal}),
  ]);
  first.abort();
  second.abort();
  assert.equal(attempts.length, 1);
  assert.equal(attempts[0].init.signal.aborted, true);
  assert.deepEqual((await abandoned).map(({status}) => status), ["rejected", "rejected"]);
  const fresh = request("/fictional");
  assert.equal(attempts.length, 2);
  attempts[1].resolve(Response.json({value: 2}));
  assert.deepEqual(await fresh, {value: 2});
});

test("overlapping callers share one API error and the next call retries", async (t) => {
  const attempts = fakeFetch(t);
  const failed = Promise.allSettled([request("/fictional"), request("/fictional")]);
  assert.equal(attempts.length, 1);
  attempts[0].resolve(Response.json({error: {code: "fixture", message: "Fixture unavailable"}}, {status: 500}));
  const [first, second] = await failed;
  assert.equal(first.reason.code, "fixture");
  assert.equal(first.reason, second.reason);

  const fresh = request("/fictional");
  assert.equal(attempts.length, 2);
  attempts[1].resolve(Response.json({value: 2}));
  assert.deepEqual(await fresh, {value: 2});
});

test("query strings, headers and methods are isolated", async (t) => {
  const attempts = fakeFetch(t);
  const requests = [
    request("/fictional?a=1", {headers: new Headers({"x-view": "one"})}),
    request("/fictional?a=2", {headers: [["x-view", "one"]]}),
    request("/fictional?a=1", {headers: {"x-view": "two"}}),
    request("/fictional?a=1", {method: "HEAD", headers: {"x-view": "one"}}),
    request("/fictional?a=1", {method: "HEAD", headers: {"x-view": "one"}}),
  ];
  assert.equal(attempts.length, 5);
  assert.equal(attempts[0].init.headers.get("x-view"), "one");
  attempts.forEach(({resolve}, index) => resolve(Response.json({value: index})));
  assert.deepEqual(await Promise.all(requests), [0, 1, 2, 3, 4].map(value => ({value})));
});

test("the next read after an owner write cannot join an earlier request", async (t) => {
  const attempts = fakeFetch(t);
  const old = request("/fictional?view=all");
  const write = request("/fictional/entry", {method: "PATCH", body: "{}"});
  const during = request("/fictional?view=all");
  assert.equal(attempts.length, 3);
  attempts[1].resolve(new Response(null, {status: 204}));
  await write;

  const fresh = request("/fictional?view=all");
  assert.equal(attempts.length, 4);
  attempts[0].resolve(Response.json({value: "old"}));
  attempts[2].resolve(Response.json({value: "during"}));
  await Promise.all([old, during]);

  const second = request("/fictional?view=all");
  assert.equal(attempts.length, 4);
  attempts[3].resolve(Response.json({value: "new"}));
  assert.deepEqual(await Promise.all([fresh, second]), [{value: "new"}, {value: "new"}]);
});
