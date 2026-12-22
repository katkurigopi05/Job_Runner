// Types mirrored by hand from packages/career/contracts.py (section B), plus
// the fetchers and pure formatting/request helpers for /tracker recruiter
// threads and follow-up drafts. Change both files together.

export const MAX_DRAFT_CHARS = 4_000;

export type DraftProvider = "local" | "kaggle";

export const DEFAULT_DRAFT_PROVIDER: DraftProvider = "local";

export const DRAFT_PROVIDER_LABELS: Record<DraftProvider, string> = {
  local: "Local",
  kaggle: "Kaggle",
};

export interface ThreadMessage {
  received_at: string;
  from_addr: string;
  subject: string | null;
  classification: string | null;
}

export interface ThreadOut {
  application_id: string;
  messages: ThreadMessage[];
  days_since_last_contact: number | null;
}

export interface FollowupRequest {
  provider: DraftProvider;
  share_mail: boolean;
}

export interface FollowupOut {
  id: string;
  application_id: string;
  text: string;
  provider: DraftProvider;
  created_at: string;
}

/**
 * Always default to the local model and never send `share_mail: true` unless
 * the owner explicitly chose Kaggle for this draft.
 */
export function normalizeFollowupRequest(
  input?: Partial<FollowupRequest>,
): FollowupRequest {
  const provider: DraftProvider =
    input?.provider === "kaggle" ? "kaggle" : DEFAULT_DRAFT_PROVIDER;
  return {
    provider,
    share_mail: provider === "kaggle" ? Boolean(input?.share_mail) : false,
  };
}

export function extractErrorEnvelope(
  body: unknown,
  status: number,
): { code: string | null; message: string } {
  const errorObj =
    typeof body === "object" && body !== null && "error" in body
      ? (body as { error?: unknown }).error
      : null;
  const code =
    typeof errorObj === "object" &&
    errorObj !== null &&
    "code" in errorObj &&
    typeof (errorObj as { code?: unknown }).code === "string" &&
    (errorObj as { code: string }).code.trim().length > 0
      ? (errorObj as { code: string }).code.trim()
      : null;
  const message =
    typeof errorObj === "object" &&
    errorObj !== null &&
    "message" in errorObj &&
    typeof (errorObj as { message?: unknown }).message === "string" &&
    (errorObj as { message: string }).message.trim().length > 0
      ? (errorObj as { message: string }).message.trim()
      : "";
  return {
    code,
    message: message || `Request failed (${status})`,
  };
}

export function formatDaysSinceContact(days: number | null): string {
  if (days === null || !Number.isFinite(days)) return "No contact recorded";
  if (days === 0) return "Last contact today";
  if (days === 1) return "1 day since last contact";
  return `${days} days since last contact`;
}

export function formatDraftProvider(provider: DraftProvider): string {
  return DRAFT_PROVIDER_LABELS[provider];
}

export function formatFollowupDate(iso: string): string {
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return iso;
  return `${new Date(parsed).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: "UTC",
  })} UTC`;
}

export function sortDraftsNewestFirst(
  drafts: readonly FollowupOut[],
): FollowupOut[] {
  return [...drafts].sort((a, b) => {
    const delta = Date.parse(b.created_at) - Date.parse(a.created_at);
    if (!Number.isNaN(delta) && delta !== 0) return delta;
    return b.created_at.localeCompare(a.created_at);
  });
}

export class CareerFollowupsApiError extends Error {
  status: number;
  code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.name = "CareerFollowupsApiError";
    this.status = status;
    this.code = code;
  }
}

async function followupsFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/applications/${path}`, {
    cache: "no-store",
    ...init,
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const { code, message } = extractErrorEnvelope(body, res.status);
    throw new CareerFollowupsApiError(message, res.status, code);
  }
  return body as T;
}

export function fetchApplicationThread(
  applicationId: string,
  signal?: AbortSignal,
): Promise<ThreadOut> {
  return followupsFetch<ThreadOut>(
    `${encodeURIComponent(applicationId)}/thread`,
    { signal },
  );
}

export function fetchApplicationFollowups(
  applicationId: string,
  signal?: AbortSignal,
): Promise<FollowupOut[]> {
  return followupsFetch<FollowupOut[]>(
    `${encodeURIComponent(applicationId)}/followups`,
    { signal },
  );
}

export function createApplicationFollowup(
  applicationId: string,
  request?: Partial<FollowupRequest>,
  signal?: AbortSignal,
): Promise<FollowupOut> {
  return followupsFetch<FollowupOut>(
    `${encodeURIComponent(applicationId)}/followups`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(normalizeFollowupRequest(request)),
      signal,
    },
  );
}
