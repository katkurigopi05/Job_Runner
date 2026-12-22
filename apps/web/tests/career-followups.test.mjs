// Unit tests for career-followups helpers, request normalization, error
// envelope extraction, and API fetchers.
import assert from "node:assert/strict";
import { afterEach, describe, test } from "node:test";

import {
  CareerFollowupsApiError,
  DEFAULT_DRAFT_PROVIDER,
  MAX_DRAFT_CHARS,
  createApplicationFollowup,
  extractErrorEnvelope,
  fetchApplicationFollowups,
  fetchApplicationThread,
  formatDaysSinceContact,
  formatDraftProvider,
  formatFollowupDate,
  normalizeFollowupRequest,
  sortDraftsNewestFirst,
} from "../src/lib/career-followups.ts";

describe("follow-up request normalization and formatting", () => {
  test("constants match packages/career/contracts.py", () => {
    assert.equal(MAX_DRAFT_CHARS, 4_000);
    assert.equal(DEFAULT_DRAFT_PROVIDER, "local");
  });

  test("defaults to local and forces share_mail false for local drafts", () => {
    assert.deepEqual(normalizeFollowupRequest(), {
      provider: "local",
      share_mail: false,
    });
    assert.deepEqual(
      normalizeFollowupRequest({ provider: "local", share_mail: true }),
      { provider: "local", share_mail: false },
    );
  });

  test("allows share_mail only when provider is kaggle", () => {
    assert.deepEqual(normalizeFollowupRequest({ provider: "kaggle" }), {
      provider: "kaggle",
      share_mail: false,
    });
    assert.deepEqual(
      normalizeFollowupRequest({ provider: "kaggle", share_mail: true }),
      { provider: "kaggle", share_mail: true },
    );
  });

  test("formats days since last contact cleanly", () => {
    assert.equal(formatDaysSinceContact(null), "No contact recorded");
    assert.equal(formatDaysSinceContact(0), "Last contact today");
    assert.equal(formatDaysSinceContact(1), "1 day since last contact");
    assert.equal(formatDaysSinceContact(9), "9 days since last contact");
  });

  test("formats providers and UTC dates cleanly", () => {
    assert.equal(formatDraftProvider("local"), "Local");
    assert.equal(formatDraftProvider("kaggle"), "Kaggle");
    assert.match(formatFollowupDate("2026-03-10T15:30:00Z"), /Mar 10, 2026.*UTC/);
    assert.equal(formatFollowupDate("not-a-date"), "not-a-date");
  });

  test("sorts drafts newest first without mutating input", () => {
    const input = [
      {
        id: "draft-1",
        application_id: "app-1",
        text: "Older",
        provider: "local",
        created_at: "2026-03-01T10:00:00Z",
      },
      {
        id: "draft-2",
        application_id: "app-1",
        text: "Newer",
        provider: "kaggle",
        created_at: "2026-03-08T12:00:00Z",
      },
    ];
    const sorted = sortDraftsNewestFirst(input);
    assert.deepEqual(
      sorted.map((d) => d.id),
      ["draft-2", "draft-1"],
    );
    assert.deepEqual(
      input.map((d) => d.id),
      ["draft-1", "draft-2"],
    );
  });

  test("extracts {error:{code,message}} envelopes and falls back cleanly", () => {
    assert.deepEqual(
      extractErrorEnvelope(
        { error: { code: "INVALID_REQUEST", message: "Protected topic refused." } },
        400,
      ),
      { code: "INVALID_REQUEST", message: "Protected topic refused." },
    );
    assert.deepEqual(extractErrorEnvelope({ detail: "ignored" }, 502), {
      code: null,
      message: "Request failed (502)",
    });
    assert.deepEqual(extractErrorEnvelope(null, 500), {
      code: null,
      message: "Request failed (500)",
    });
  });
});

describe("follow-up fetchers", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("fetchApplicationThread calls GET /api/applications/{id}/thread", async () => {
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url, init });
      return new Response(
        JSON.stringify({
          application_id: "app-123",
          messages: [
            {
              received_at: "2026-03-01T12:00:00Z",
              from_addr: "recruiter@acme.example",
              subject: "Checking in",
              classification: "interview",
            },
          ],
          days_since_last_contact: 7,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const thread = await fetchApplicationThread("app-123");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/api/applications/app-123/thread");
    assert.equal(thread.days_since_last_contact, 7);
    assert.equal(thread.messages[0].from_addr, "recruiter@acme.example");
  });

  test("fetchApplicationFollowups calls GET /api/applications/{id}/followups", async () => {
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url, init });
      return new Response(
        JSON.stringify([
          {
            id: "draft-1",
            application_id: "app-123",
            text: "Hello again.",
            provider: "local",
            created_at: "2026-03-05T10:00:00Z",
          },
        ]),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const drafts = await fetchApplicationFollowups("app-123");
    assert.equal(calls[0].url, "/api/applications/app-123/followups");
    assert.equal(drafts.length, 1);
    assert.equal(drafts[0].text, "Hello again.");
  });

  test("createApplicationFollowup posts normalized body and surfaces error envelope message", async () => {
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url, init });
      if (calls.length === 1) {
        return new Response(
          JSON.stringify({
            id: "draft-2",
            application_id: "app-123",
            text: "Following up on the role.",
            provider: "local",
            created_at: "2026-03-09T14:00:00Z",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          error: {
            code: "INVALID_REQUEST",
            message: "Refused: follow-ups cannot mention salary expectations.",
          },
        }),
        { status: 400, headers: { "Content-Type": "application/json" } },
      );
    };

    const created = await createApplicationFollowup("app-123", {
      provider: "local",
      share_mail: true,
    });
    assert.equal(calls[0].url, "/api/applications/app-123/followups");
    assert.equal(calls[0].init.method, "POST");
    assert.deepEqual(JSON.parse(calls[0].init.body), {
      provider: "local",
      share_mail: false,
    });
    assert.equal(created.id, "draft-2");

    await assert.rejects(
      () =>
        createApplicationFollowup("app-123", {
          provider: "kaggle",
          share_mail: true,
        }),
      (err) => {
        assert.ok(err instanceof CareerFollowupsApiError);
        assert.equal(err.status, 400);
        assert.equal(err.code, "INVALID_REQUEST");
        assert.equal(
          err.message,
          "Refused: follow-ups cannot mention salary expectations.",
        );
        return true;
      },
    );
    assert.deepEqual(JSON.parse(calls[1].init.body), {
      provider: "kaggle",
      share_mail: true,
    });
  });
});
