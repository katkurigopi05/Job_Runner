import assert from "node:assert/strict";
import { test } from "node:test";
import { splitSourceText } from "../src/lib/reply-blocks.ts";

test("groups cited and uncited excerpts and preserves their literal text", () => {
  const text = [
    "Counts go here.",
    "",
    "Source text [P1]:",
    "````text",
    "**literal Markdown**",
    "Source text [P99]:",
    "```text",
    "An embedded fence",
    "```",
    "````",
    "",
    "Keep this paragraph.",
    "Source text from P2, not cited:",
    "```text",
    "Second excerpt",
    "```",
  ].join("\n");

  const { body, sources } = splitSourceText(text);
  assert.match(body, /^Counts go here\.\s+Keep this paragraph\.$/);
  assert.deepEqual(sources, [
    {
      heading: "Source text [P1]:",
      text: "**literal Markdown**\nSource text [P99]:\n```text\nAn embedded fence\n```",
    },
    { heading: "Source text from P2, not cited:", text: "Second excerpt" },
  ]);
});

test("leaves incomplete excerpts and unrelated fences in the reply", () => {
  const text = "Intro\n\n```text\nUnrelated sample\n```\n\nSource text [P1]:\n```text\nPartial";
  assert.deepEqual(splitSourceText(text), { body: text, sources: [], details: null });
});

test("keeps the answer and moves how the search was done out of it", () => {
  const text = [
    "- Engineer at Acme [P1]: Needs SQL.",
    "",
    "Search details:",
    "```text",
    "Searched 75 of 75 open postings.",
    "```",
    "",
    "Source text [P1]:",
    "```text",
    "Must know SQL",
    "```",
  ].join("\n");
  const { body, sources, details } = splitSourceText(text);
  assert.equal(body.trim(), "- Engineer at Acme [P1]: Needs SQL.");
  assert.equal(details, "Searched 75 of 75 open postings.");
  assert.deepEqual(sources, [{ heading: "Source text [P1]:", text: "Must know SQL" }]);
});
