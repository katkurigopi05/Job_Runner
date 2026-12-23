import assert from "node:assert/strict";
import test from "node:test";

import { LAYOUTS, savedAs } from "../src/lib/studio-layout.ts";

test("the first choice is the owner's setting, then each layout once", () => {
  assert.deepEqual(LAYOUTS.map((layout) => layout.value), ["", "standard", "compact", "ats"]);
});

test("a saved version names the layout its file is in", () => {
  assert.equal(savedAs(3, "ats"), "Saved as v3 in the ATS-friendly layout.");
  assert.equal(savedAs(3, undefined), "Saved as v3.");
});
