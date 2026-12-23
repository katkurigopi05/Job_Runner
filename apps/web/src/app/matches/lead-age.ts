const DAY_MS = 86_400_000;

function daysAgo(when: string, now: Date) {
  const days = Math.max(0, Math.floor((now.getTime() - new Date(when).getTime()) / DAY_MS));
  if (days === 0) return "today";
  return days === 1 ? "1 day ago" : `${days} days ago`;
}

/** How old a lead is: when the source says it was posted, or when we first saw it. */
export function leadAge(
  lead: { published_at: string | null; first_seen_at: string },
  now: Date,
) {
  return lead.published_at
    ? `posted ${daysAgo(lead.published_at, now)}`
    : `first seen ${daysAgo(lead.first_seen_at, now)}, no posting date`;
}
