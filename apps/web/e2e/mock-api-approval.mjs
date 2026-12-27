// Deterministic mock of one application at review, answering as the real API
// does: an approval has to name the version shown, and a send that may have
// arrived has to be settled before anything else.
// `show({ review })` (wired to `POST /__approval`) parks it, and called again
// it changes what is parked, as another tab or a new run would.

import { createHash } from "node:crypto";

const applicationId = "00000000-0000-4000-8000-000000000020";

const UNCERTAIN_SEND =
  "the last attempt to send this may have reached the employer, so check with " +
  "them and choose “It was sent” or “It was not sent” on the Finish page first";
const CHANGED_SINCE_SHOWN =
  "This application changed since you opened it. Look it over again, then approve it.";

const UNSETTLED = ["submission_uncertain", "attempted_at", "reason"];
const settled = (review) =>
  Object.fromEntries(Object.entries(review).filter(([key]) => !UNSETTLED.includes(key)));

export function createApprovalHandler({ now, candidateId, profileId }) {
  let application = null;

  const fingerprint = () =>
    createHash("sha256").update(JSON.stringify(application.review)).digest("hex");
  const shown = () => ({
    ...application,
    review_fingerprint: application.status === "needs_review" ? fingerprint() : null,
  });

  return {
    reset() {
      application = null;
    },
    show({ review }) {
      application = {
        id: applicationId, candidate_id: candidateId, profile_id: profileId,
        url: "https://boards.greenhouse.io/examplecloud/jobs/4100200300", ats: "greenhouse",
        status: "needs_review", outcome: null, failure_reason: null,
        created_at: now, updated_at: now, tailored_resume_id: null, review,
      };
      return shown();
    },
    handle(req, requestUrl, body, json) {
      if (application === null) return false;
      const key = `${req.method} ${requestUrl.pathname}`;
      const base = `/applications/${applicationId}`;
      const refuse = (message) => {
        json({ error: { code: "invalid_state", message } }, 409);
        return true;
      };
      const become = (changes) => {
        application = { ...application, ...changes };
        json(shown());
        return true;
      };

      if (key === "GET /applications") {
        json([{ ...shown(), match: null }]);
        return true;
      }
      if (key === `POST ${base}/review`) {
        const isUncertain = Boolean(application.review.submission_uncertain);
        if (isUncertain) return refuse(`cannot ${body.approve ? "approve" : "reject"}: ${UNCERTAIN_SEND}`);
        if (!body.approve) return become({ status: "failed", failure_reason: "rejected_at_review" });
        if (body.review_fingerprint !== fingerprint()) return refuse(CHANGED_SINCE_SHOWN);
        // The approval commits `running` with the task: the run has yet to start.
        return become({ status: "running", review: { ...application.review, owner_approved: true } });
      }
      if (key === `POST ${base}/submitted`) {
        return become({ status: "submitted", review: settled(application.review) });
      }
      if (key === `POST ${base}/not-submitted`) {
        if (!application.review.submission_uncertain) {
          return refuse("no attempt to send this application is recorded");
        }
        return become({ review: settled(application.review) });
      }
      return false;
    },
  };
}
