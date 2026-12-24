const DAY_MS = 86_400_000;
const SOON_DAYS = 7;
/** Past this distance a day and month alone could mean the wrong year. */
const YEAR_NEEDED_DAYS = 300;
/** The owner's zone, as on the Desk and the calendar. */
const OWNER_TZ = "America/Los_Angeles";

/** What a posting's stated closing date (YYYY-MM-DD) means today, in the owner's zone. */
export function closesText(closesOn: string, now: Date): string {
  const closes = Date.parse(`${closesOn}T00:00:00Z`);
  const today = Date.parse(
    `${new Intl.DateTimeFormat("en-CA", { timeZone: OWNER_TZ }).format(now)}T00:00:00Z`,
  );
  const days = Math.round((closes - today) / DAY_MS);
  if (days === 0) return "Closes today";
  if (days > 0 && days <= SOON_DAYS) return `Closes in ${days} ${days === 1 ? "day" : "days"}`;

  const day = new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
    ...(Math.abs(days) > YEAR_NEEDED_DAYS ? { year: "numeric" as const } : {}),
  }).format(closes);
  return days > 0 ? `Closes ${day}` : `Closing date passed ${day}`;
}
