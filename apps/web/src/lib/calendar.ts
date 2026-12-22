// Types mirrored by hand from packages/career/contracts.py (§D Calendar), the
// fetchers, and Pacific Time display. Change both files together.
// Owner, 2026-12-21: the calendar is shown in PT, labelled PST or PDT for that date.

export const CALENDAR_TZ = "America/Los_Angeles";
export const MAX_ICS_BYTES = 2 * 1024 * 1024;

export interface CalendarSourceOut {
  configured: boolean;
  last_refreshed_at: string | null;
  last_error: string | null;
}

export interface CalendarEventOut {
  id: string;
  uid: string;
  summary: string;
  location: string | null;
  /** UTC ISO from the API. */
  starts_at: string;
  ends_at: string | null;
  all_day: boolean;
  /** The PT date of an all-day event, YYYY-MM-DD. */
  all_day_date: string | null;
  application_id: string | null;
  suggested_application_id: string | null;
}

const DAY = new Intl.DateTimeFormat("en-US", {
  timeZone: CALENDAR_TZ, weekday: "short", month: "short", day: "numeric",
});
const TIME = new Intl.DateTimeFormat("en-US", {
  timeZone: CALENDAR_TZ, hour: "numeric", minute: "2-digit", timeZoneName: "short",
});
const UTC_DAY = new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC", weekday: "short", month: "short", day: "numeric",
});

/** "Tue, Mar 16 · 10:00 AM PDT": always PT, with that date's offset named. */
export function formatPt(iso: string): string {
  const at = new Date(iso);
  return `${DAY.format(at)} · ${TIME.format(at)}`;
}

/** "PST" or "PDT" for that instant. */
export function ptZoneName(iso: string): string {
  const part = TIME.formatToParts(new Date(iso)).find((p) => p.type === "timeZoneName");
  return part?.value ?? "PT";
}

/**
 * An all-day event is a PT date, shown as that date: formatting it as a
 * time would move it to the day before in any zone west of UTC.
 */
export function formatAllDay(day: string): string {
  return `${UTC_DAY.format(new Date(`${day}T00:00:00Z`))} · all day`;
}

export function eventWhen(event: CalendarEventOut): string {
  if (event.all_day && event.all_day_date) return formatAllDay(event.all_day_date);
  return formatPt(event.starts_at);
}

export function icsBlocker(file: { name: string; size: number } | null): string | null {
  if (!file) return "Choose an .ics file.";
  if (!file.name.toLowerCase().endsWith(".ics")) return "That is not an .ics file.";
  if (file.size > MAX_ICS_BYTES) return "The calendar file is larger than 2 MB.";
  return null;
}

export class CalendarApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "CalendarApiError";
    this.status = status;
  }
}

async function calendarFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/calendar${path}`, { cache: "no-store", ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const message = typeof body?.error?.message === "string" ? body.error.message : "";
    throw new CalendarApiError(message || `Request failed (${res.status})`, res.status);
  }
  return body as T;
}

function json(method: string, payload: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) };
}

export const calendarApi = {
  events: () => calendarFetch<CalendarEventOut[]>("/events"),
  source: () => calendarFetch<CalendarSourceOut>("/source"),
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return calendarFetch<{ stored: number }>("/upload", { method: "POST", body: form });
  },
  /** The address is sent once and never comes back: the answer is configured/not. */
  setSource: (url: string) => calendarFetch<CalendarSourceOut>("/source", json("PUT", { url })),
  clearSource: () => calendarFetch<CalendarSourceOut>("/source", { method: "DELETE" }),
  refresh: () => calendarFetch<CalendarSourceOut>("/refresh", { method: "POST" }),
  link: (id: string, applicationId: string | null) =>
    calendarFetch<CalendarEventOut>(`/events/${id}/link`, json("PUT", { application_id: applicationId })),
};
