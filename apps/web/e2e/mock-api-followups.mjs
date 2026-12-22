// Deterministic mock of the /tracker recruiter thread and follow-up drafts API:
//   GET  /applications/:id/thread
//   GET  /applications/:id/followups
//   POST /applications/:id/followups
//   POST /__followups-mode  { refuseMessage?, threadError? }

function initialThreads() {
  return {
    "synthetic-application": {
      application_id: "synthetic-application",
      days_since_last_contact: 8,
      messages: [
        {
          received_at: "2026-01-07T16:15:00Z",
          from_addr: "maya.recruiter@example.com",
          subject: "Interview schedule for Agent Tools",
          classification: "interview",
        },
        {
          received_at: "2026-01-10T18:30:00Z",
          from_addr: "maya.recruiter@example.com",
          subject: "Re: Interview schedule for Agent Tools",
          classification: "info_request",
        },
      ],
    },
    "synthetic-second": {
      application_id: "synthetic-second",
      days_since_last_contact: null,
      messages: [],
    },
  };
}

function initialDrafts() {
  return {
    "synthetic-application": [
      {
        id: "00000000-0000-4000-8600-000000000001",
        application_id: "synthetic-application",
        text: "Hi Maya, checking in on next steps for the Agent Tools role.",
        provider: "local",
        created_at: "2026-01-12T15:00:00Z",
      },
    ],
    "synthetic-second": [],
  };
}

export function createFollowupsHandler() {
  let mode = { refuseMessage: "", threadError: "" };
  let threads = initialThreads();
  let drafts = initialDrafts();
  let seq = 1;

  return {
    reset() {
      mode = { refuseMessage: "", threadError: "" };
      threads = initialThreads();
      drafts = initialDrafts();
      seq = 1;
    },
    setMode(next) {
      mode = {
        refuseMessage: next?.refuseMessage ?? "",
        threadError: next?.threadError ?? "",
      };
      return { ok: true };
    },
    handle(req, url, body, json) {
      const threadMatch = /^\/applications\/([^/]+)\/thread$/.exec(url.pathname);
      if (threadMatch && req.method === "GET") {
        if (mode.threadError) {
          json(
            { error: { code: "thread_unavailable", message: mode.threadError } },
            503,
          );
          return true;
        }
        const appId = decodeURIComponent(threadMatch[1]);
        const thread = threads[appId];
        if (!thread) {
          json(
            { error: { code: "not_found", message: `Application ${appId} not found.` } },
            404,
          );
          return true;
        }
        json(thread);
        return true;
      }

      const followupsMatch = /^\/applications\/([^/]+)\/followups$/.exec(url.pathname);
      if (!followupsMatch) return false;

      const appId = decodeURIComponent(followupsMatch[1]);
      if (!(appId in drafts)) {
        json(
          { error: { code: "not_found", message: `Application ${appId} not found.` } },
          404,
        );
        return true;
      }

      if (req.method === "GET") {
        json(drafts[appId]);
        return true;
      }

      if (req.method === "POST") {
        if (mode.refuseMessage) {
          json(
            { error: { code: "invalid_request", message: mode.refuseMessage } },
            400,
          );
          return true;
        }
        const provider = body?.provider === "kaggle" ? "kaggle" : "local";
        const shareMail = Boolean(body?.share_mail);
        seq += 1;
        const created = {
          id: `00000000-0000-4000-8600-${String(seq).padStart(12, "0")}`,
          application_id: appId,
          text:
            provider === "kaggle"
              ? shareMail
                ? "Hi Maya, following up on your last note regarding Agent Tools."
                : "Hi Maya, following up via Kaggle without sharing mail context."
              : "Hi Maya, following up on my Software Engineer, Agent Tools application.",
          provider,
          created_at: `2026-01-15T12:${String(seq).padStart(2, "0")}:00Z`,
        };
        drafts[appId] = [created, ...drafts[appId]];
        json(created, 201);
        return true;
      }

      return false;
    },
  };
}
