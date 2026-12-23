import assert from "node:assert/strict";
import test from "node:test";

import { LAYOUTS, layoutName } from "../src/lib/studio-layout.ts";

test("the first choice is the owner's setting, then each layout once", () => {
  assert.deepEqual(LAYOUTS.map((layout) => layout.value), ["", "standard", "compact", "ats"]);
});

test("a saved version's layout is named without the aside", () => {
  assert.equal(layoutName("ats"), "ATS-friendly");
  assert.equal(layoutName("standard"), "Standard");
});
