import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";

const SPECS = new URL("../e2e/", import.meta.url);

test("no browser test can use the computer's own voice", () => {
  const specs = readdirSync(SPECS).filter((name) => name.endsWith(".spec.ts"));
  assert.ok(specs.length > 0);
  for (const name of specs) {
    const text = readFileSync(new URL(name, SPECS), "utf8");
    assert.match(text, /from "\.\/silent"/, `${name} must take its test from ./silent`);
    assert.doesNotMatch(text, /from "@playwright\/test"/, `${name} would skip the silent voice`);
  }
});

test("the test browser is muted", () => {
  const config = readFileSync(new URL("../playwright.config.ts", import.meta.url), "utf8");
  assert.match(config, /--mute-audio/);
});
