import assert from "node:assert/strict";
import { test } from "node:test";
import { EDITORIAL_OFF, editorialEdits, editorialRequest } from "../src/lib/studio-editorial.ts";

test("with the mode off nothing about it is sent, whatever was typed", () => {
  assert.deepEqual(editorialRequest(EDITORIAL_OFF), {});
  assert.deepEqual(editorialRequest({ isOn: false, sample: "Mine.", locked: ["projects"] }), {});
  assert.deepEqual(editorialRequest({ isOn: true, sample: " Mine. ", locked: ["projects"] }), {
    editorial: true, writing_sample: "Mine.", locked_sections: ["projects"],
  });
});

test("only the bullets the mode reworded are saved as line changes", () => {
  const row = (text, original, line_id) => ({ text, origin: "rewrite", label: "", original, line_id });
  const preview = {
    tailored_by: "kaggle",
    bullets: [
      { original: "A", tailored: "A2", status: "edited" },
      { original: "B", tailored: "B2", status: "rewritten" },
      { original: "C", tailored: "C", status: "refused" },
    ],
    lines: { experience: [row("A2", "A", "experience:1"), row("B2", "B", "experience:2"), row("C", null, "experience:3")] },
  };
  assert.deepEqual(editorialEdits(preview), [
    { line_id: "experience:1", original: "A", tailored: "A2", answered_by: "kaggle" },
  ]);
});
