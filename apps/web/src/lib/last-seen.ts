const DAY_MS = 86_400_000;
/** From this many days unseen the card says so. It is a note: nothing is hidden by it. */
export const LAST_SEEN_NOTE_DAYS = 14;

/** What to say of an open job its board has not listed lately, or null. */
export function lastSeenNote(
  job: { last_seen_at: string | null; closed: boolean },
  now: Date,
): string | null {
  if (job.closed || !job.last_seen_at) return null;
  const days = Math.floor((now.getTime() - new Date(job.last_seen_at).getTime()) / DAY_MS);
  if (days < LAST_SEEN_NOTE_DAYS) return null;
  return `Last seen on the job board ${days.toLocaleString("en-US")} days ago. It may be closed.`;
}
