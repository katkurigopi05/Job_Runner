/** What the button on a job says once an application for it exists. */

export interface QueuedApplication {
  id: string;
  url: string;
  status: string;
  failure_reason?: string | null;
}

export type QueueBadge = { label: string; href: string; variant: "go" | "attn" | "stop" | "wait" };

const REFRESH_MS = 3_000;

const BADGES: Record<string, QueueBadge> = {
  queued: { label: "Queued", href: "/applications", variant: "wait" },
  running: { label: "Tailoring…", href: "/applications", variant: "wait" },
  needs_review: { label: "Ready for review", href: "/review", variant: "attn" },
  needs_otp: { label: "Needs OTP", href: "/review", variant: "attn" },
  submitted: { label: "Submitted", href: "/applications", variant: "go" },
  failed: { label: "Failed", href: "/applications", variant: "stop" },
};

/** A captcha is not a failure: the job waits for the owner on Finish. */
const BY_HAND: QueueBadge = { label: "Finish by hand", href: "/finish", variant: "attn" };

export function badgeOf(application: QueuedApplication): QueueBadge {
  if (
    application.status === "failed" &&
    application.failure_reason === "manual_completion_required"
  ) {
    return BY_HAND;
  }
  return (
    BADGES[application.status] ?? {
      label: application.status,
      href: "/applications",
      variant: "wait",
    }
  );
}

/** The list's own row before the one this page made: only the list moves on. */
export function currentApplication(
  listed: QueuedApplication[] | undefined,
  justQueued: QueuedApplication | null,
  postingUrl: string,
): QueuedApplication | null {
  const row = listed?.find(
    (application) => application.id === justQueued?.id || application.url === postingUrl,
  );
  return row ?? justQueued;
}

/** How often to ask again: only while something is queued or being written. */
export function refreshEvery(listed: QueuedApplication[] | undefined): number | false {
  const isMoving = listed?.some(
    ({ status }) => status === "queued" || status === "running",
  );
  return isMoving ? REFRESH_MS : false;
}
