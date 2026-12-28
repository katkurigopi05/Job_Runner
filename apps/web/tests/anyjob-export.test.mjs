import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

import { practiceExportUrl } from "../src/lib/anyjob-api.ts";

test("the practice download describes its contents before the link", () => {
  const path = new URL("../src/components/interview-anyjob/save-practice.tsx", import.meta.url);
  const { outputText } = ts.transpileModule(readFileSync(path, "utf8"), {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  });
  const require = createRequire(path);
  const exports = {};
  const load = (name) => name === "@/lib/anyjob-api" ? { practiceExportUrl } : require(name);
  new Function("require", "exports", outputText)(load, exports);

  const html = renderToStaticMarkup(createElement(exports.SavePractice, { sessionId: "practice/a" }));
  assert.match(html, /the job, your spoken answers as text, the interviewer’s replies, any résumé lines used, and feedback when available\. It contains no audio\.<\/p><a/);
  assert.match(html, /href="\/api\/interview\/any-job\/sessions\/practice%2Fa\/export"/);
  assert.match(html, /aria-describedby="any-job-export-description"[^>]*>Save this practice<\/a>/);
});
